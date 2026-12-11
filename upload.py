import requests

url = "http://127.0.0.1:8000/api/v1/documents"
token = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIwODM4MGRmOS01YzNjLTRhNDgtOGQzYS01MGZlZjQ5YTA3MWYiLCJ0eXBlIjoiYWNjZXNzIiwidHYiOjAsImlhdCI6MTc5MTQ0MDU2NCwiZXhwIjoxNzkxNDQyMzY0fQ.0wzeFtQATMgipZ4K-zyq2jhgnHGuaMqrvPSRAYgl8mU" 

headers = {"Authorization": f"Bearer {token}"}

with open(r"C:\Users\PANTHULU RAVI RAJA\OneDrive\Documents\policy.pdf", "rb") as f:
    files = {"file": f}
    response = requests.post(url, headers=headers, files=files)
    
print(f"Status Code: {response.status_code}")
print(response.json())