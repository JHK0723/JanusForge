import requests

response = requests.post("https://janusforge.zapdos.me/recover_jobs")

print(response.json())
