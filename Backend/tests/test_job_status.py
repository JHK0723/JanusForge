import requests

response = requests.get("https://janusforge.zapdos.me/job_status")

print(response.json())
