"""Remote inference adapters. All paid execution passes through Broker."""
import base64
import os
import time
from urllib.parse import quote, urlsplit

import httpx

from .config import CAPABILITIES, KEYS

MAX_BODY = 32 * 1024 * 1024


class ProviderError(RuntimeError):
    def __init__(self, message, retry=False):
        super().__init__(message)
        self.retry = retry


def decode(value):
    if not isinstance(value,str) or len(value) > MAX_BODY:
        raise ProviderError("Invalid image encoding")
    return base64.b64decode(value, validate=True)


def response_object(response):
    result = response.json()
    if not isinstance(result, dict):
        raise ProviderError("Provider returned an invalid response")
    return result


class Adapter:
    base = ""
    output_hosts = ()
    probe_path = ""

    def __init__(self, provider, key, client):
        self.provider = provider
        self.key = key
        self.client = client
        self.root = provider.endpoint.rstrip("/") or self.base
        self.deadline = time.monotonic() + provider.timeout

    def auth(self):
        return {"Authorization": f"Bearer {self.key}"}

    def request(self, method, path, *, headers=None, authenticated=True, **kwargs):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise ProviderError("Provider deadline exceeded")
        url = path if path.startswith("https://") else self.root + path
        request_headers = self.auth() if authenticated else {}
        request_headers.update(headers or {})
        try:
            with self.client.stream(method, url, headers=request_headers, timeout=remaining,
                                    follow_redirects=False, **kwargs) as response:
                if not response.is_success:
                    raise ProviderError(f"Provider returned HTTP {response.status_code}", response.status_code == 429)
                buf = bytearray()
                for chunk in response.iter_bytes():
                    if len(buf) + len(chunk) > MAX_BODY or time.monotonic() > self.deadline:
                        raise ProviderError("Provider response exceeded limits")
                    buf.extend(chunk)
                return httpx.Response(response.status_code, headers=response.headers, content=bytes(buf))
        except (httpx.ConnectError, httpx.ConnectTimeout):
            raise ProviderError("Provider connection unavailable", True) from None
        except httpx.HTTPError:
            raise ProviderError("Provider transport failed") from None

    @staticmethod
    def safe_url(url, hosts):
        if not isinstance(url, str):
            raise ProviderError("Invalid provider output URL")
        try:
            parsed = urlsplit(url)
            port = parsed.port
        except ValueError:
            raise ProviderError("Invalid provider output URL") from None
        host = parsed.hostname or ""
        if (parsed.scheme != "https" or not host or parsed.username or parsed.password or port not in (None,443)
                or not any(suffix and (host == suffix or (suffix.startswith(".") and host.endswith(suffix)))
                           for suffix in hosts)):
            raise ProviderError("Untrusted provider output URL")
        return url

    def download(self, url):
        hosts = self.output_hosts + (urlsplit(self.root).hostname,)
        try:
            return self.request("GET",self.safe_url(url, hosts),authenticated=False).content
        except ProviderError as exc:
            # A generation that returned a download URL may already be billed.
            raise ProviderError(str(exc)) from None

    def poll(self, url, hosts, parse):
        safe = self.safe_url(url, hosts)
        while time.monotonic() + 1 < self.deadline:
            time.sleep(1)
            try:
                result = parse(response_object(self.request("GET",safe)))
            except ProviderError as exc:
                # The generation already started. Retrying the entire request could incur another charge.
                if exc.retry:
                    continue
                raise
            if result:
                return self.download(result)
        raise ProviderError("Provider job did not finish in time")

    def image_result(self, data):
        if isinstance(data,str):
            return self.download(data) if data.startswith("https://") else decode(data)
        if not isinstance(data, dict):
            raise ProviderError("Provider returned an invalid image result")
        if data.get("b64_json"):
            return decode(data["b64_json"])
        return self.download(data["url"])

    def probe(self):
        if not self.probe_path:
            return "no non-billable probe"
        self.request("GET",self.probe_path)
        return "reachable"


class ChatAdapter(Adapter):
    probe_path = "/models"
    token_field = "max_tokens"

    def chat(self, model, prompt, image, base_path=""):
        content = prompt
        if image:
            content = [{"type":"text","text":prompt},
                       {"type":"image_url","image_url":{"url":self.data_url(image)}}]
        return self.request("POST",base_path+"/chat/completions",json={
            "model":model,"messages":[{"role":"user","content":content}],self.token_field:1200,
        }).json()["choices"][0]["message"]["content"]

    @staticmethod
    def data_url(image):
        return "data:image/jpeg;base64," + base64.b64encode(image).decode()


class OpenAI(ChatAdapter):
    base = "https://api.openai.com/v1"
    output_hosts = (".blob.core.windows.net", ".openai.com")
    token_field = "max_completion_tokens"

    def run(self, cap, model, prompt, size, image):
        if cap != "image":
            return self.chat(model,prompt,image)
        body = {**self.provider.image_options,"model":model,"prompt":prompt,"n":1}
        body.setdefault("size","1024x1792" if model=="dall-e-3" else "1024x1536")
        return self.image_result(self.request("POST","/images/generations",json=body).json()["data"][0])


class Gemini(Adapter):
    base = "https://generativelanguage.googleapis.com/v1beta"
    probe_path = "/models"

    def auth(self):
        return {"x-goog-api-key":self.key}

    def run(self, cap, model, prompt, size, image):
        model = quote(model.removeprefix("models/"),safe="-._")
        if cap == "image" and model.startswith("imagen-"):
            raise ProviderError("Choose a Gemini image model. Imagen is no longer available through Gemini.")
        parts = [{"text":prompt}]
        if image:
            parts.append({"inlineData":{"mimeType":"image/jpeg","data":base64.b64encode(image).decode()}})
        options = {"maxOutputTokens":1200}
        if cap == "image":
            image_config = {"aspectRatio":"2:3"}
            if model.startswith(("gemini-3-pro-image","gemini-3.1-pro-image","gemini-3.1-flash-image","gemini-nano-banana-")):
                image_config["imageSize"] = "4K"
            image_config.update(self.provider.image_options)
            options = {"responseModalities":["IMAGE"],"imageConfig":image_config}
        result = self.request("POST",f"/models/{model}:generateContent",json={
            "contents":[{"parts":parts}],"generationConfig":options,
        }).json()["candidates"][0]["content"]["parts"]
        if cap == "image":
            return decode(next(p["inlineData"]["data"] for p in result if "inlineData" in p and not p.get("thought")))
        return "".join(p["text"] for p in result if "text" in p and not p.get("thought"))


class Anthropic(Adapter):
    base = "https://api.anthropic.com/v1"
    probe_path = "/models"

    def auth(self):
        return {"x-api-key":self.key,"anthropic-version":"2023-06-01"}

    def run(self, cap, model, prompt, size, image):
        parts = []
        if image:
            parts.append({"type":"image","source":{"type":"base64","media_type":"image/jpeg",
                                                   "data":base64.b64encode(image).decode()}})
        parts.append({"type":"text","text":prompt})
        data = self.request("POST","/messages",json={
            "model":model,"max_tokens":2600 if cap=="svg" else 1000,"messages":[{"role":"user","content":parts}],
        }).json()
        return "".join(part["text"] for part in data["content"] if part["type"]=="text")


class Stability(Adapter):
    base = "https://api.stability.ai/v2beta/stable-image/generate"

    def run(self, cap, model, prompt, size, image):
        if model not in ("core","ultra","sd3","sd3.5-large","sd3.5-medium","sd3.5-large-turbo","sd3.5-flash"):
            raise ProviderError("Unsupported Stability model")
        body = {"aspect_ratio":"2:3", **self.provider.image_options, "prompt":prompt,"output_format":"png"}
        path = model
        if model.startswith("sd3"):
            path = "sd3"
            if model != "sd3":
                body["model"] = model
        return self.request("POST","/"+path,headers={"Accept":"image/*"},
                            files={key:(None,str(value)) for key,value in body.items()}).content


class Flux(Adapter):
    base = "https://api.bfl.ai/v1"
    output_hosts = (".blob.core.windows.net", ".bfl.ai", ".bfl.ml")

    def auth(self):
        return {"x-key":self.key}

    def run(self, cap, model, prompt, size, image):
        body = {"width":1024,"height":1536,**self.provider.image_options,"prompt":prompt}
        data = self.request("POST","/"+quote(model,safe="-._"),json=body).json()

        def parse(result):
            status = result.get("status")
            if status in ("Pending","Processing",None):
                return None
            if status != "Ready":
                raise ProviderError("FLUX rejected the generation")
            return result["result"]["sample"]

        return self.poll(data["polling_url"],("api.bfl.ai",".bfl.ai",urlsplit(self.root).hostname),parse)


class HuggingFace(ChatAdapter):
    base = "https://router.huggingface.co"

    def run(self, cap, model, prompt, size, image):
        if cap in ("text", "vision"):
            return self.chat(model,prompt,image,base_path="" if self.provider.endpoint else "/v1")
        path = "" if self.provider.endpoint else "/hf-inference/models/" + quote(model,safe="/-._")
        return self.request("POST",path,json={"inputs":prompt,
                            "parameters":{"width":1024,"height":1536,**self.provider.image_options}}).content

    def probe(self):
        if self.provider.endpoint:
            return "no non-billable probe"
        self.request("GET","/v1/models")
        return "reachable"


class Together(ChatAdapter):
    base = "https://api.together.ai/v1"
    output_hosts = (".together.ai",".together.xyz")

    def run(self, cap, model, prompt, size, image):
        if cap != "image":
            return self.chat(model,prompt,image)
        params = {"width":1024,"height":1536,**self.provider.image_options,
                  "model":model,"prompt":prompt,"n":1,"response_format":"base64"}
        return self.image_result(self.request("POST","/images/generations",json=params).json()["data"][0])


class Replicate(Adapter):
    base = "https://api.replicate.com/v1"
    output_hosts = (".replicate.delivery","replicate.delivery")

    def run(self, cap, model, prompt, size, image):
        inputs = {"aspect_ratio":"2:3",**self.provider.image_options,"prompt":prompt}
        if ":" in model:
            path, data = "/predictions", {"version":model.split(":",1)[1],"input":inputs}
        else:
            path, data = f"/models/{quote(model,safe='/-._')}/predictions", {"input":inputs}
        data = response_object(self.request("POST",path,json=data))

        def parse(result):
            status = result.get("status")
            if status in ("starting","processing"):
                return None
            if status != "succeeded":
                raise ProviderError("Replicate prediction failed")
            output = result["output"]
            return output[0] if isinstance(output,list) else output

        output = parse(data)
        if output:
            return self.download(output)
        return self.poll(data["urls"]["get"],(urlsplit(self.root).hostname,),parse)


class OpenRouter(ChatAdapter):
    base = "https://openrouter.ai/api/v1"
    output_hosts = (".openrouter.ai",)

    def run(self, cap, model, prompt, size, image):
        if cap != "image":
            return self.chat(model,prompt,image)
        data = self.request("POST","/chat/completions",json={
            "model":model,"messages":[{"role":"user","content":prompt}],
            "modalities":["image","text"],"image_config":{"aspect_ratio":"2:3",**self.provider.image_options},
        }).json()
        url = data["choices"][0]["message"]["images"][0]["image_url"]["url"]
        return decode(url.split(",",1)[1]) if url.startswith("data:image/") else self.download(url)


class Custom(Adapter):
    def run(self, cap, model, prompt, size, image):
        data = self.request("POST","",json={
            "capability":cap,"model":model,"prompt":prompt,"width":size[0],"height":size[1],
            "image_base64":base64.b64encode(image).decode() if image else None,
            "options":self.provider.image_options if cap=="image" else {},
        }).json()
        return decode(data["image_base64"]) if cap == "image" else data["text"]


class Local:
    @staticmethod
    def probe():
        return "ready"

    @staticmethod
    def run(cap, generate):
        return generate() if cap in CAPABILITIES["local"] and generate is not None else None


ADAPTERS = {
    "openai":OpenAI,"gemini":Gemini,"anthropic":Anthropic,"stability":Stability,"flux":Flux,
    "huggingface":HuggingFace,"together":Together,"replicate":Replicate,"openrouter":OpenRouter,
    "custom":Custom,"local":Local,
}


def key_for(p):
    return os.getenv(p.key_env or KEYS[p.kind],"") if p.kind!="local" else ""


def endpoint_allowed(p):
    if not p.endpoint:
        return True
    # Endpoint overrides are provisioned by the process owner, even when selected in the dashboard.
    return p.endpoint.rstrip("/") in {value.strip().rstrip("/") for value in
                                     os.getenv("PIN_ALLOWED_PROVIDER_ENDPOINTS","").split(",") if value.strip()}


class Broker:
    def __init__(self, store, clock, client=None):
        self.store, self.clock = store, clock
        self.client = client or httpx.Client(trust_env=False)

    def run(self, cfg, cap, prompt, size, local=None, image=None, validate=None):
        for p in sorted(cfg.providers, key=lambda item: (item.priority,item.id)):
            if not p.enabled:
                continue
            if p.kind=="local":
                value = Local.run(cap, local)
                if value is not None:
                    return value,p.id
                continue
            if cap not in p.models or not cfg.paid_enabled:
                continue
            key = key_for(p)
            if not key or not endpoint_allowed(p):
                continue
            for attempt in range(p.retries+1):
                now = self.clock()
                if not self.store.reserve(now.date().isoformat(),p.cost_microusd[cap]):
                    break
                try:
                    value = ADAPTERS[p.kind](p,key,self.client).run(cap,p.models[cap],prompt,size,image)
                    value = validate(value) if validate else value
                    if not value:
                        raise ProviderError("Empty provider result")
                    self.store.event(self.clock().isoformat(),"info",f"Provider {p.id} {cap} succeeded")
                    return value,p.id
                except ProviderError as exc:
                    self.store.event(self.clock().isoformat(),"warning",f"Provider {p.id} {cap}: {exc}")
                    if not exc.retry or attempt==p.retries:
                        break
                    time.sleep(min(2 ** attempt,4))
                except (TypeError,ValueError,KeyError,IndexError,StopIteration,OSError,OverflowError):
                    self.store.event(self.clock().isoformat(),"warning",f"Provider {p.id} {cap}: invalid result")
                    break
        return None,None

    def health(self, p, probe=False):
        if not p.enabled:
            return "disabled"
        if p.kind=="local":
            return Local.probe()
        if not key_for(p):
            return "missing key"
        if not endpoint_allowed(p):
            return "endpoint needs host approval"
        if not probe:
            return "configured"
        try:
            return ADAPTERS[p.kind](p,key_for(p),self.client).probe()
        except ProviderError as exc:
            return str(exc)

