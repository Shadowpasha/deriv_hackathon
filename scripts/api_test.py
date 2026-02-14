import requests
import time

response = requests.post("http://localhost:8000/api/run-test", json={
  "url": "https://home.deriv.com/dashboard/signup-email?residence=fr&utm_source=",
})

run_id = response.json()["run_id"]
print(f"Test started with ID: {run_id}")

# Poll for completion
while True:
    status_response = requests.get(f"http://localhost:8000/api/status/{run_id}")
    status = status_response.json()["status"]
    print(f"Status: {status}")

    if status in ["completed", "failed"]:
        break

    time.sleep(10)

results = requests.get(f"http://localhost:8000/api/results/{run_id}")
print(results.json())