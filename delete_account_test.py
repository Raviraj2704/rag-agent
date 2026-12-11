import requests

base_url = "http://127.0.0.1:8000/api/v1"

# 1. Log in as User A to get a fresh token
login_data = {"email": "userA@test.com", "password": "password123"}
res_login = requests.post(f"{base_url}/auth/login", json=login_data)

if res_login.status_code != 200:
    print("Login failed:", res_login.json())
    exit()

token_a = res_login.json().get("access_token")
headers_a = {"Authorization": f"Bearer {token_a}"}
print("User A logged in successfully.")

# IDs belonging to User A
doc_id = "8b1639c2-a0c8-4856-8b60-b9869a184253"
conv_id = "28ed4712-498a-4ccc-954e-d72d0b21f4b9"

# 2. Delete User A's account
print("\nDeleting User A's account...")
delete_payload = {"password": "password123"}
res_delete = requests.post(f"{base_url}/auth/delete-account", headers=headers_a, json=delete_payload)

print(f"Delete Account Status: {res_delete.status_code}")
print("Response:", res_delete.json() if res_delete.text else "No content")

# 3. Verify User A can no longer log in
print("\nVerifying User A login is blocked...")
res_relogin = requests.post(f"{base_url}/auth/login", json=login_data)
print(f"Re-login Status: {res_relogin.status_code} (Expected 401 or 404)")

# 4. Verify Document and Conversation are gone from database
print("\nVerifying Document is wiped...")
res_check_doc = requests.get(f"{base_url}/documents/{doc_id}", headers=headers_a)
print(f"Document Status: {res_check_doc.status_code} (Expected 401 or 404)")

print("\nVerifying Conversation is wiped...")
res_check_conv = requests.get(f"{base_url}/conversations/{conv_id}", headers=headers_a)
print(f"Conversation Status: {res_check_conv.status_code} (Expected 401 or 404)")