# CloudBite — Cloud-Native Food Delivery Platform

A beginner-friendly AWS student project built with **Flask**, **Amazon DynamoDB**, **Amazon SNS**, **AWS IAM**, and **Amazon EC2**.

## Features
- **Three Operational Roles:**
  - **Customer:** Register/log in, place orders from a synthetic sample menu, and track only their own orders.
  - **Restaurant Kitchen:** View the live order queue and advance orders from `PLACED` -> `PREPARING` -> `READY_FOR_PICKUP`.
  - **Delivery Rider:** View unclaimed `READY_FOR_PICKUP` orders, claim an order (`OUT_FOR_DELIVERY`), and mark assigned orders `DELIVERED`.
- **AWS Integration:**
  - **DynamoDB (`CloudBite_Users`, `CloudBite_Orders`):** On-demand NoSQL tables using conditional writes to prevent duplicate accounts and race conditions when claiming or advancing orders.
  - **SNS (`CloudBite-Order-Alerts`):** Publishes automated, non-PII operational order alerts to confirmed subscribers on a shared topic.
  - **IAM Instance Role (`CloudBite-EC2-Role`):** Grants least-privilege DynamoDB and SNS permissions to EC2 without storing AWS access keys in code or GitHub.

## Repository Structure
```text
.
├── templates/
│   ├── index.html
│   ├── login.html
│   ├── register.html
│   └── dashboard.html
├── app.py
├── requirements.txt
├── README.md
└── .gitignore
```

## Required AWS Resources (`us-east-1`)
1. **DynamoDB Table 1:** `CloudBite_Users` (Partition key: `email`, String, On-demand capacity)
2. **DynamoDB Table 2:** `CloudBite_Orders` (Partition key: `order_id`, String, On-demand capacity)
3. **SNS Standard Topic:** `CloudBite-Order-Alerts` with at least one confirmed Email subscription
4. **IAM Policy & Role:** `CloudBite-App-Policy` attached to `CloudBite-EC2-Role`
5. **EC2 Instance:** Amazon Linux 2023 (`t2.micro` or `t3.micro`), IAM role attached, Security Group allowing TCP `22` and TCP `8000` from your IP only.

## Setup & Run on EC2 (Amazon Linux 2023)

1. Install system tools and clone your GitHub repository:
   ```bash
   sudo dnf update -y
   sudo dnf install -y git python3 python3-pip
   git clone https://github.com/<YOUR-USERNAME>/CloudBite.git
   cd CloudBite
   ```

2. Create a virtual environment and install dependencies:
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   ```

3. Set environment variables (replace `<YOUR_ACCOUNT_ID>` with your 12-digit AWS Account ID):
   ```bash
   export AWS_REGION="us-east-1"
   export DYNAMODB_USERS_TABLE="CloudBite_Users"
   export DYNAMODB_ORDERS_TABLE="CloudBite_Orders"
   export SNS_TOPIC_ARN="arn:aws:sns:us-east-1:<YOUR_ACCOUNT_ID>:CloudBite-Order-Alerts"
   export FLASK_SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
   ```

4. Start the application with Gunicorn:
   ```bash
   gunicorn --bind 0.0.0.0:8000 app:app
   ```

5. Open `http://<EC2-PUBLIC-IP>:8000` in your browser (use HTTP, not HTTPS, for this lab). Press `Ctrl + C` in SSH to stop the server.

## Notes & Limitations
- **Synthetic Data Only:** Uses HTTP on port `8000` for lab simplicity. Production deployments must use HTTPS with a TLS certificate.
- **Shared SNS Topic:** All confirmed subscribers to `CloudBite-Order-Alerts` receive order status emails. Private customer details (email, street address) are intentionally excluded from SNS messages.
- **DynamoDB Scan:** `dashboard` uses `Scan` for simplicity with small lab datasets; production apps at scale should add Global Secondary Indexes (GSIs).
