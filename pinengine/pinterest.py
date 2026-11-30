import base64
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import httpx

BASE = "https://api.pinterest.com/v5"


class PublishError(RuntimeError):
    def __init__(self, message, outcome, delay=0):
        super().__init__(message)
        self.outcome, self.delay = outcome, delay


def delay_seconds(headers):
    value = headers.get("retry-after")
    if value:
        try:
            return min(86_400, max(15,int(value)))
        except ValueError:
            try:
                return min(86_400,max(15,int((parsedate_to_datetime(value)-datetime.now(timezone.utc)).total_seconds())))
            except (TypeError,ValueError,OverflowError):
                pass
    try:
        return min(86_400,max(60,int(headers.get("x-ratelimit-reset",900))))
    except ValueError:
        return 900


class Pinterest:
    def __init__(self, token="", client=None):
        self.token = token
        self.client = client or httpx.Client(timeout=30, follow_redirects=False, trust_env=False)

    @property
    def headers(self):
        return {"Authorization":f"Bearer {self.token}"}

    @staticmethod
    def payload(pin, data, content_type, *, allow_missing_board=False):
        board = pin.get("board")
        if board or not allow_missing_board:
            if not isinstance(board, str) or not re.fullmatch(r"\d{1,30}", board):
                raise PublishError("Pinterest needs a numeric board ID", "failed")
        if content_type not in ("image/png", "image/jpeg") or not data or len(data) > 20_000_000:
            raise PublishError("Pinterest needs a JPEG or PNG under 20 MB", "failed")
        for field, limit in (("title",100),("description",800),("alt",500)):
            if not isinstance(pin.get(field), str) or len(pin[field]) > limit:
                raise PublishError(f"Pinterest {field} must have at most {limit} characters", "failed")
        payload = {
            "title":pin["title"], "description":pin["description"], "alt_text":pin["alt"],
            "media_source":{"source_type":"image_base64","content_type":content_type,
                            "data":base64.b64encode(data).decode("ascii")},
        }
        if board:
            payload["board_id"] = board
        if pin.get("ai_generated"):
            payload["ai_disclosures"] = {"values":["AI_MODIFIED"]}
        return payload

    def create(self, pin, data, content_type):
        if not self.token:
            raise PublishError("Pinterest token missing","failed")
        payload = self.payload(pin, data, content_type)
        try:
            response = self.client.post(BASE+"/pins",headers=self.headers,json=payload,follow_redirects=False)
        except (httpx.ConnectError,httpx.ConnectTimeout,httpx.PoolTimeout):
            raise PublishError("Pinterest connection unavailable","retry",300) from None
        except httpx.HTTPError:
            raise PublishError("Pinterest response unavailable. Check the board before retrying.","uncertain") from None
        if response.status_code==429:
            raise PublishError("Pinterest rate limit","retry",delay_seconds(response.headers))
        if response.status_code in (400,401,403,404,413,415,422):
            raise PublishError(f"Pinterest rejected the request (HTTP {response.status_code})","failed")
        if response.is_success:
            try:
                pin_id = response.json()["id"]
                if isinstance(pin_id,str) and re.fullmatch(r"\d{1,30}",pin_id):
                    return pin_id
            except (ValueError,TypeError,KeyError):
                pass
        raise PublishError("Pinterest did not confirm a pin ID. Check the board before retrying.","uncertain")

    def read(self, path, params=None):
        if not self.token:
            raise ValueError("Configure a Pinterest token")
        try:
            response = self.client.get(BASE+path,headers=self.headers,params=params,follow_redirects=False)
            if not response.is_success:
                raise ValueError(f"Pinterest returned HTTP {response.status_code}")
            try:
                result = response.json()
            except ValueError:
                raise ValueError("Pinterest returned an invalid response") from None
            if not isinstance(result,dict):
                raise ValueError("Pinterest returned an invalid response")
            return result
        except (httpx.HTTPError,httpx.InvalidURL):
            raise ValueError("Pinterest connection failed") from None

    def trends(self, region):
        if not re.fullmatch(r"[A-Z]{2}",region):
            raise ValueError("Use a two-letter Pinterest trend region")
        data = self.read(f"/trends/keywords/{region}/top/growing",{"limit":15})
        trends = data.get("trends")
        if not isinstance(trends,list):
            raise ValueError("Pinterest returned an invalid trends response")
        return [item["keyword"][:80] for item in trends[:15]
                if isinstance(item,dict) and isinstance(item.get("keyword"),str)]

    def analytics(self, pin_id, today):
        if not re.fullmatch(r"\d{1,30}",pin_id):
            raise ValueError("Invalid Pinterest pin ID")
        # Query completed dates only.
        return self.read(f"/pins/{pin_id}/analytics",{
            "start_date":str(today-timedelta(days=7)),"end_date":str(today-timedelta(days=1)),
            "metric_types":"IMPRESSION,SAVE,OUTBOUND_CLICK",
        })

