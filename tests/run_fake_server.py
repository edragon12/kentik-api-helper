"""Start the fake Kentik API on port 8765 for manual testing (no real Kentik needed).

  py tests/run_fake_server.py
  set KENTIK_API_BASE_URL=http://127.0.0.1:8765          (PowerShell: $env:KENTIK_API_BASE_URL="...")
  then use email tester@example.com and token test-token-1234567890 in the app.
"""
import time
import fake_kentik

if __name__ == "__main__":
    print("fake Kentik API:", fake_kentik.FakeKentik().start(8765))
    time.sleep(10 ** 6)
