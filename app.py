import hmac
import os
import secrets
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from functools import wraps

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from flask import (
    Flask,
    abort,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)

# Configuration from environment variables (never hardcode secrets or credentials)
AWS_REGION = os.environ.get("AWS_REGION", "us-east-1").strip() or "us-east-1"
USERS_TABLE_NAME = (
    os.environ.get("DYNAMODB_USERS_TABLE", "CloudBite_Users").strip()
    or "CloudBite_Users"
)
ORDERS_TABLE_NAME = (
    os.environ.get("DYNAMODB_ORDERS_TABLE", "CloudBite_Orders").strip()
    or "CloudBite_Orders"
)
SNS_TOPIC_ARN = os.environ.get("SNS_TOPIC_ARN", "").strip()

_configured_secret = os.environ.get("FLASK_SECRET_KEY", "").strip()
if _configured_secret:
    app.secret_key = _configured_secret
else:
    app.secret_key = secrets.token_hex(32)
    app.logger.warning(
        "FLASK_SECRET_KEY is not set; using a temporary process-only secret key."
    )

app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

# Synthetic sample menu (no extra table needed)
MENU_ITEMS = [
    {
        "id": "m1",
        "name": "Classic Margherita Pizza",
        "restaurant": "Bella Napoli Kitchen",
        "price": Decimal("12.00"),
        "description": "Tomato sauce, mozzarella, and fresh basil.",
    },
    {
        "id": "m2",
        "name": "Crispy Chicken Wrap",
        "restaurant": "Urban Grill",
        "price": Decimal("9.50"),
        "description": "Seasoned chicken with crisp herb slaw.",
    },
    {
        "id": "m3",
        "name": "Veggie Paneer Bowl",
        "restaurant": "Spice Route",
        "price": Decimal("11.00"),
        "description": "Spiced paneer cubes over warm saffron rice.",
    },
    {
        "id": "m4",
        "name": "Iced Cold Brew Coffee",
        "restaurant": "Bean & Leaf",
        "price": Decimal("4.50"),
        "description": "Slow-steeped 12-hour chilled coffee.",
    },
]
MENU_BY_ID = {item["id"]: item for item in MENU_ITEMS}

VALID_ROLES = {"customer", "kitchen", "rider"}
ROLE_LABELS = {
    "customer": "Customer",
    "kitchen": "Restaurant Kitchen",
    "rider": "Delivery Rider",
}

KITCHEN_TRANSITIONS = {
    "PREPARING": "PLACED",
    "READY_FOR_PICKUP": "PREPARING",
}


def get_dynamodb_resource():
    return boto3.resource("dynamodb", region_name=AWS_REGION)


def get_sns_client():
    return boto3.client("sns", region_name=AWS_REGION)


def utc_now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_csrf_token():
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_hex(32)
        session["csrf_token"] = token
    return token


def verify_csrf():
    session_token = session.get("csrf_token", "")
    form_token = request.form.get("csrf_token", "")
    if not session_token or not form_token:
        abort(403)
    if not hmac.compare_digest(str(session_token), str(form_token)):
        abort(403)


@app.context_processor
def inject_template_globals():
    current_user = None
    if session.get("user_email"):
        current_user = {
            "email": session.get("user_email"),
            "name": session.get("user_name"),
            "role": session.get("user_role"),
            "role_label": ROLE_LABELS.get(session.get("user_role", ""), "User"),
        }
    return {
        "csrf_token": get_csrf_token(),
        "current_user": current_user,
        "role_labels": ROLE_LABELS,
    }


def login_required(allowed_roles=None):
    def decorator(view_func):
        @wraps(view_func)
        def wrapped(*args, **kwargs):
            if not session.get("user_email"):
                flash("Please log in to continue.", "error")
                return redirect(url_for("login"))
            user_role = session.get("user_role")
            if allowed_roles is not None and user_role not in allowed_roles:
                abort(403)
            return view_func(*args, **kwargs)

        return wrapped

    return decorator


def publish_order_sns(order, event_label):
    """Publish a non-PII operational alert to the shared SNS topic."""
    if not SNS_TOPIC_ARN:
        return False, "SNS_TOPIC_ARN is not configured; notification skipped."

    subject = f"CloudBite {order['order_id']} - {order['status']}"[:100]
    message = (
        "CloudBite Live Order Notification\n"
        f"Event: {event_label}\n"
        f"Order ID: {order['order_id']}\n"
        f"Restaurant: {order['restaurant_name']}\n"
        f"Item: {order['item_name']} x{order['quantity']} (${order['total_price']})\n"
        f"Status: {order['status']}\n"
        f"Updated At: {order['updated_at']}\n\n"
        "Note: Shared topic alert for lab testing. Private customer data is omitted."
    )

    try:
        sns = get_sns_client()
        sns.publish(
            TopicArn=SNS_TOPIC_ARN,
            Subject=subject,
            Message=message,
        )
        return True, "SNS notification published."
    except (ClientError, BotoCoreError) as exc:
        app.logger.error("SNS publish failed: %s", exc)
        return False, f"SNS publish failed: {exc}"


@app.errorhandler(403)
def handle_forbidden(_error):
    return (
        "<h1>403 Forbidden</h1>"
        "<p>You do not have permission for this action, or your form token expired.</p>"
        f'<p><a href="{url_for("dashboard")}">Return to Dashboard</a></p>',
        403,
    )


@app.errorhandler(404)
def handle_not_found(_error):
    return (
        "<h1>404 Not Found</h1>"
        "<p>The requested page does not exist.</p>"
        f'<p><a href="{url_for("index")}">Return Home</a></p>',
        404,
    )


@app.route("/health")
def health():
    return {"status": "ok", "region": AWS_REGION}, 200


@app.route("/")
def index():
    return render_template("index.html", menu_items=MENU_ITEMS)


@app.route("/register", methods=["GET", "POST"])
def register():
    if session.get("user_email"):
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        verify_csrf()
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        role = request.form.get("role", "").strip().lower()

        if not name or len(name) > 80:
            flash("Please enter a valid name (1-80 characters).", "error")
            return render_template("register.html")

        if "@" not in email or "." not in email.split("@")[-1] or len(email) > 120:
            flash("Please enter a valid email address.", "error")
            return render_template("register.html")

        if len(password) < 6:
            flash("Password must be at least 6 characters long.", "error")
            return render_template("register.html")

        if role not in VALID_ROLES:
            flash("Please select a valid role.", "error")
            return render_template("register.html")

        try:
            users_table = get_dynamodb_resource().Table(USERS_TABLE_NAME)
            users_table.put_item(
                Item={
                    "email": email,
                    "name": name,
                    "role": role,
                    "password_hash": generate_password_hash(password),
                    "created_at": utc_now_iso(),
                },
                ConditionExpression="attribute_not_exists(email)",
            )
            flash("Registration complete. Please log in.", "success")
            return redirect(url_for("login"))
        except ClientError as exc:
            error_code = exc.response.get("Error", {}).get("Code", "")
            if error_code == "ConditionalCheckFailedException":
                flash("That email is already registered. Please log in instead.", "error")
            else:
                app.logger.error("DynamoDB registration error: %s", exc)
                flash(f"AWS DynamoDB error: {exc}", "error")
        except BotoCoreError as exc:
            app.logger.error("AWS connection error: %s", exc)
            flash(f"AWS connection error: {exc}", "error")

    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("user_email"):
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        verify_csrf()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not email or not password:
            flash("Email and password are required.", "error")
            return render_template("login.html")

        try:
            users_table = get_dynamodb_resource().Table(USERS_TABLE_NAME)
            resp = users_table.get_item(Key={"email": email})
            user = resp.get("Item")
            if not user or not check_password_hash(user.get("password_hash", ""), password):
                flash("Invalid email or password.", "error")
                return render_template("login.html")

            session.clear()
            session["user_email"] = user["email"]
            session["user_name"] = user["name"]
            session["user_role"] = user["role"]
            session["csrf_token"] = secrets.token_hex(32)
            flash(f"Welcome back, {user['name']}!", "success")
            return redirect(url_for("dashboard"))
        except (ClientError, BotoCoreError) as exc:
            app.logger.error("DynamoDB login error: %s", exc)
            flash(f"AWS DynamoDB error: {exc}", "error")

    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    verify_csrf()
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("login"))


@app.route("/dashboard")
@login_required()
def dashboard():
    user_email = session["user_email"]
    user_role = session["user_role"]
    orders = []

    try:
        orders_table = get_dynamodb_resource().Table(ORDERS_TABLE_NAME)
        scan_kwargs = {}
        all_items = []
        while True:
            resp = orders_table.scan(**scan_kwargs)
            all_items.extend(resp.get("Items", []))
            last_key = resp.get("LastEvaluatedKey")
            if not last_key:
                break
            scan_kwargs["ExclusiveStartKey"] = last_key

        if user_role == "customer":
            orders = [
                item for item in all_items if item.get("customer_email") == user_email
            ]
        elif user_role == "kitchen":
            orders = all_items
        elif user_role == "rider":
            orders = [
                item
                for item in all_items
                if item.get("status") == "READY_FOR_PICKUP"
                or item.get("rider_email") == user_email
            ]

        orders.sort(key=lambda item: item.get("created_at", ""), reverse=True)
    except (ClientError, BotoCoreError) as exc:
        app.logger.error("DynamoDB scan error: %s", exc)
        flash(f"Could not load orders from DynamoDB: {exc}", "error")

    return render_template(
        "dashboard.html",
        orders=orders,
        menu_items=MENU_ITEMS,
        sns_configured=bool(SNS_TOPIC_ARN),
        aws_region=AWS_REGION,
        orders_table=ORDERS_TABLE_NAME,
    )


@app.route("/orders/create", methods=["POST"])
@login_required(allowed_roles={"customer"})
def create_order():
    verify_csrf()
    item_id = request.form.get("item_id", "").strip()
    raw_qty = request.form.get("quantity", "1").strip()
    delivery_address = request.form.get("delivery_address", "").strip()

    menu_item = MENU_BY_ID.get(item_id)
    if not menu_item:
        flash("Please choose a valid menu item.", "error")
        return redirect(url_for("dashboard"))

    try:
        quantity = int(raw_qty)
    except ValueError:
        quantity = 0

    if quantity < 1 or quantity > 10:
        flash("Quantity must be between 1 and 10.", "error")
        return redirect(url_for("dashboard"))

    if len(delivery_address) < 3 or len(delivery_address) > 150:
        flash("Please enter a synthetic delivery address (3-150 characters).", "error")
        return redirect(url_for("dashboard"))

    now = utc_now_iso()
    total_price = (menu_item["price"] * quantity).quantize(Decimal("0.01"))
    order = {
        "order_id": f"ORD-{uuid.uuid4().hex[:8].upper()}",
        "customer_email": session["user_email"],
        "customer_name": session["user_name"],
        "restaurant_name": menu_item["restaurant"],
        "item_name": menu_item["name"],
        "quantity": quantity,
        "total_price": total_price,
        "delivery_address": delivery_address,
        "status": "PLACED",
        "rider_email": "",
        "rider_name": "",
        "created_at": now,
        "updated_at": now,
    }

    try:
        orders_table = get_dynamodb_resource().Table(ORDERS_TABLE_NAME)
        orders_table.put_item(
            Item=order,
            ConditionExpression="attribute_not_exists(order_id)",
        )
    except (ClientError, BotoCoreError) as exc:
        app.logger.error("Failed to create order: %s", exc)
        flash(f"Failed to save order to DynamoDB: {exc}", "error")
        return redirect(url_for("dashboard"))

    sns_ok, sns_msg = publish_order_sns(order, "New Order Placed")
    if sns_ok:
        flash(f"Order {order['order_id']} placed! {sns_msg}", "success")
    else:
        flash(f"Order {order['order_id']} saved in DynamoDB, but {sns_msg}", "warning")

    return redirect(url_for("dashboard"))


@app.route("/orders/<order_id>/kitchen-advance", methods=["POST"])
@login_required(allowed_roles={"kitchen"})
def kitchen_advance(order_id):
    verify_csrf()
    next_status = request.form.get("next_status", "").strip().upper()
    expected_status = KITCHEN_TRANSITIONS.get(next_status)

    if not expected_status:
        flash("Invalid kitchen status transition.", "error")
        return redirect(url_for("dashboard"))

    try:
        orders_table = get_dynamodb_resource().Table(ORDERS_TABLE_NAME)
        resp = orders_table.update_item(
            Key={"order_id": order_id},
            UpdateExpression="SET #st = :next_status, updated_at = :now",
            ConditionExpression="attribute_exists(order_id) AND #st = :expected_status",
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues={
                ":next_status": next_status,
                ":expected_status": expected_status,
                ":now": utc_now_iso(),
            },
            ReturnValues="ALL_NEW",
        )
        updated_order = resp["Attributes"]
    except ClientError as exc:
        error_code = exc.response.get("Error", {}).get("Code", "")
        if error_code == "ConditionalCheckFailedException":
            flash(
                f"Order {order_id} could not move to {next_status} because its status already changed.",
                "error",
            )
        else:
            app.logger.error("Kitchen update error: %s", exc)
            flash(f"AWS DynamoDB error: {exc}", "error")
        return redirect(url_for("dashboard"))
    except BotoCoreError as exc:
        app.logger.error("AWS connection error: %s", exc)
        flash(f"AWS connection error: {exc}", "error")
        return redirect(url_for("dashboard"))

    sns_ok, sns_msg = publish_order_sns(updated_order, f"Kitchen updated to {next_status}")
    if sns_ok:
        flash(f"Order {order_id} is now {next_status}. {sns_msg}", "success")
    else:
        flash(f"Order {order_id} updated to {next_status}, but {sns_msg}", "warning")

    return redirect(url_for("dashboard"))


@app.route("/orders/<order_id>/rider-claim", methods=["POST"])
@login_required(allowed_roles={"rider"})
def rider_claim(order_id):
    verify_csrf()
    try:
        orders_table = get_dynamodb_resource().Table(ORDERS_TABLE_NAME)
        resp = orders_table.update_item(
            Key={"order_id": order_id},
            UpdateExpression=(
                "SET #st = :out_status, rider_email = :rider_email, "
                "rider_name = :rider_name, updated_at = :now"
            ),
            ConditionExpression=(
                "attribute_exists(order_id) AND #st = :ready_status "
                "AND (attribute_not_exists(rider_email) OR rider_email = :empty)"
            ),
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues={
                ":out_status": "OUT_FOR_DELIVERY",
                ":ready_status": "READY_FOR_PICKUP",
                ":rider_email": session["user_email"],
                ":rider_name": session["user_name"],
                ":empty": "",
                ":now": utc_now_iso(),
            },
            ReturnValues="ALL_NEW",
        )
        updated_order = resp["Attributes"]
    except ClientError as exc:
        error_code = exc.response.get("Error", {}).get("Code", "")
        if error_code == "ConditionalCheckFailedException":
            flash(
                f"Order {order_id} is no longer available (another rider may have claimed it).",
                "error",
            )
        else:
            app.logger.error("Rider claim error: %s", exc)
            flash(f"AWS DynamoDB error: {exc}", "error")
        return redirect(url_for("dashboard"))
    except BotoCoreError as exc:
        app.logger.error("AWS connection error: %s", exc)
        flash(f"AWS connection error: {exc}", "error")
        return redirect(url_for("dashboard"))

    sns_ok, sns_msg = publish_order_sns(updated_order, "Rider picked up order")
    if sns_ok:
        flash(f"Claimed {order_id} for delivery! {sns_msg}", "success")
    else:
        flash(f"Claimed {order_id}, but {sns_msg}", "warning")

    return redirect(url_for("dashboard"))


@app.route("/orders/<order_id>/rider-deliver", methods=["POST"])
@login_required(allowed_roles={"rider"})
def rider_deliver(order_id):
    verify_csrf()
    try:
        orders_table = get_dynamodb_resource().Table(ORDERS_TABLE_NAME)
        resp = orders_table.update_item(
            Key={"order_id": order_id},
            UpdateExpression="SET #st = :delivered_status, updated_at = :now",
            ConditionExpression=(
                "attribute_exists(order_id) AND #st = :out_status "
                "AND rider_email = :rider_email"
            ),
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues={
                ":delivered_status": "DELIVERED",
                ":out_status": "OUT_FOR_DELIVERY",
                ":rider_email": session["user_email"],
                ":now": utc_now_iso(),
            },
            ReturnValues="ALL_NEW",
        )
        updated_order = resp["Attributes"]
    except ClientError as exc:
        error_code = exc.response.get("Error", {}).get("Code", "")
        if error_code == "ConditionalCheckFailedException":
            flash(
                f"Order {order_id} cannot be delivered (must be OUT_FOR_DELIVERY and assigned to you).",
                "error",
            )
        else:
            app.logger.error("Rider deliver error: %s", exc)
            flash(f"AWS DynamoDB error: {exc}", "error")
        return redirect(url_for("dashboard"))
    except BotoCoreError as exc:
        app.logger.error("AWS connection error: %s", exc)
        flash(f"AWS connection error: {exc}", "error")
        return redirect(url_for("dashboard"))

    sns_ok, sns_msg = publish_order_sns(updated_order, "Order delivered")
    if sns_ok:
        flash(f"Order {order_id} marked DELIVERED! {sns_msg}", "success")
    else:
        flash(f"Order {order_id} marked DELIVERED, but {sns_msg}", "warning")

    return redirect(url_for("dashboard"))


if __name__ == "__main__":
    # For temporary lab testing only; use Gunicorn on EC2. Debug is disabled.
    app.run(host="127.0.0.1", port=8000, debug=False)
