import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

TOKEN = "123456:test-only"
ID = "636c1f83-44f7-6bc4-0b24-88a1beb66c2d"


def headers(uid, age=0, param=None):
    data = {
        "auth_date": str(int(time.time()) - age),
        "query_id": "xx+yy",
        "user": json.dumps({"id": uid, "first_name": "Тест"}),
    }
    if param:
        data["start_param"] = param
    message = "\n".join(f"{key}={data[key]}" for key in sorted(data))
    key = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    data["hash"] = hmac.new(key, message.encode(), hashlib.sha256).hexdigest()
    return {"Authorization": "tma " + urlencode(data)}
