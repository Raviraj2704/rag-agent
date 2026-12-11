import requests

base_url = "http://127.0.0.1:8000/api/v1"

# 1. Log in as User A
login_data = {"email": "userA@test.com", "password": "password123"}
res_login = requests.post(f"{base_url}/auth/login", json=login_data)
token_a = res_login.json().get("access_token")
headers_a = {"Authorization": f"Bearer {token_a}"}

# User A's Conversation ID
conv_id = "28ed4712-498a-4ccc-954e-d72d0b21f4b9"
message_url = f"{base_url}/conversations/{conv_id}/messages"

print("Sending 16 messages to test the 15/min rate limit...\n")

for i in range(1, 17):
    payload = {"message": f"Test message {i}"}
    res = requests.post(message_url, headers=headers_a, json=payload)
    print(f"Message {i}: Status {res.status_code}")
    if res.status_code == 429:
        print("\n429 Rate Limit Hit Successfully!")
        print("Response Body:", res.json())
        print("Retry-After Header:", res.headers.get("Retry-After"))
        break