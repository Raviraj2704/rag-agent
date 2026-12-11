import requests

base_url = "http://127.0.0.1:8000/api/v1"

# 1. Ensure User B is registered
print("Registering User B...")
reg_data = {"email": "userB@test.com", "password": "password123", "name": "User B"}
requests.post(f"{base_url}/auth/register", json=reg_data)

# 2. Log in as User B
print("Logging in as User B...")
login_data = {"email": "userB@test.com", "password": "password123"}
res_login = requests.post(f"{base_url}/auth/login", json=login_data)
if res_login.status_code != 200:
    print("Login Failed! Error:", res_login.json())
    exit()

token_b = res_login.json().get("access_token")
headers_b = {"Authorization": f"Bearer {token_b}"}
print("Login successful! Token acquired.")

# User A's exact IDs
doc_id_a = "8b1639c2-a0c8-4856-8b60-b9869a184253"
conv_id_a = "28ed4712-498a-4ccc-954e-d72d0b21f4b9"

# 3. Isolation Test: Attempt to read User A's data
print("\nAttempting to read User A's document...")
res_doc = requests.get(f"{base_url}/documents/{doc_id_a}", headers=headers_b)
print(f"Document Response Status: {res_doc.status_code} (Expected 404)")

print("\nAttempting to read User A's conversation...")
res_conv = requests.get(f"{base_url}/conversations/{conv_id_a}", headers=headers_b)
print(f"Conversation Response Status: {res_conv.status_code} (Expected 404)")