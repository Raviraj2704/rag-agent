import requests

token = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIwODM4MGRmOS01YzNjLTRhNDgtOGQzYS01MGZlZjQ5YTA3MWYiLCJ0eXBlIjoiYWNjZXNzIiwidHYiOjAsImlhdCI6MTc5MTQ0MjU1OCwiZXhwIjoxNzkxNDQ0MzU4fQ.E0-4FDfXfuxnEZbvt3or1EOKsF-Jjhzn-Fzidovb1Qc"  # Your User A token
base_url = "http://127.0.0.1:8000/api/v1"
headers = {"Authorization": f"Bearer {token}"}

# 1. Create a conversation
res = requests.post(f"{base_url}/conversations", headers=headers, json={"title": "Policy Chat"})
print("Create Conversation Status:", res.status_code)
conv_data = res.json()
print("Conversation Response:", conv_data)

conv_id = conv_data.get("id")
print("\n--> USER A CONVERSATION ID:", conv_id)