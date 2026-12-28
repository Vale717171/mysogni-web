"""Test unitari per il router mysogni-web (eseguibili offline senza dipendenze esterne)."""

import asyncio
import base64
import importlib
import json
import os
import struct
import sys
import time
import types
import unittest
from pathlib import Path


def _make_jpeg(width: int = 1344, height: int = 768, sof_marker: int = 0xC0, extra_bytes: int = 0) -> bytes:
    sof_payload = struct.pack(">BHHB", 8, height, width, 3) + b"\x01\x11\x00\x02\x11\x00\x03\x11\x00"
    sof = bytes([0xFF, sof_marker]) + struct.pack(">H", len(sof_payload) + 2) + sof_payload
    sos = b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00" + (b"\x00" * extra_bytes)
    return b"\xff\xd8" + sof + sos + b"\xff\xd9"


def _install_stubs():
    class _Image:
        @classmethod
        def debian_slim(cls, **_kw):
            return cls()

        def pip_install(self, *_args, **_kw):
            return self

        def apt_install(self, *_args, **_kw):
            return self

        def env(self, *_args, **_kw):
            return self

        def add_local_file(self, *_args, **_kw):
            return self

    class _Obj:
        @classmethod
        def from_name(cls, *_args, **_kw):
            return cls()

        def reload(self):
            pass

        def listdir(self, *_args, **_kw):
            return []

        def remove_file(self, *_args, **_kw):
            pass

    class _App:
        def __init__(self, *_args, **_kw):
            pass

        def function(self, **_kw):
            return lambda fn: fn

    class _Cls(_Obj):
        pass

    modal = types.ModuleType("modal")
    modal.Image = _Image
    modal.App = _App
    modal.Volume = _Obj
    modal.Dict = _Obj
    modal.Secret = _Obj
    modal.Cls = _Cls
    modal.concurrent = lambda **_kw: (lambda fn: fn)
    modal.asgi_app = lambda **_kw: (lambda fn: fn)
    modal.exception = types.SimpleNamespace(NotFoundError=type("NotFoundError", (Exception,), {}))
    sys.modules["modal"] = modal

    class HTTPException(Exception):
        def __init__(self, status_code, detail=""):
            super().__init__(detail)
            self.status_code = status_code
            self.detail = detail

    class _FastAPI:
        def __init__(self, **_kw):
            self.routes = {}

        def add_middleware(self, *_args, **_kw):
            pass

        def get(self, path):
            return lambda fn: self.routes.__setitem__(("GET", path), fn) or fn

        def post(self, path):
            return lambda fn: self.routes.__setitem__(("POST", path), fn) or fn

        def delete(self, path):
            return lambda fn: self.routes.__setitem__(("DELETE", path), fn) or fn

    fastapi = types.ModuleType("fastapi")
    fastapi.Depends = lambda x: x
    fastapi.FastAPI = _FastAPI
    fastapi.Header = lambda default="": default
    fastapi.HTTPException = HTTPException
    fastapi.middleware = types.ModuleType("fastapi.middleware")
    fastapi.middleware.cors = types.ModuleType("fastapi.middleware.cors")
    fastapi.middleware.cors.CORSMiddleware = object
    fastapi.responses = types.ModuleType("fastapi.responses")
    fastapi.responses.FileResponse = object
    sys.modules["fastapi"] = fastapi
    sys.modules["fastapi.middleware"] = fastapi.middleware
    sys.modules["fastapi.middleware.cors"] = fastapi.middleware.cors
    sys.modules["fastapi.responses"] = fastapi.responses

    class BaseModel:
        def __init__(self, **kwargs):
            for name, val in self.__class__.__dict__.items():
                if not name.startswith("_") and not callable(val):
                    setattr(self, name, val)
            for name, val in kwargs.items():
                setattr(self, name, val)

    pydantic = types.ModuleType("pydantic")
    pydantic.BaseModel = BaseModel
    pydantic.Field = lambda **_kw: ""
    sys.modules["pydantic"] = pydantic


class RouterErosTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _install_stubs()
        backend_dir = str(Path(__file__).resolve().parents[1] / "backend")
        if backend_dir not in sys.path:
            sys.path.insert(0, backend_dir)

    def _load(self, gpu="1", eros="1"):
        os.environ["MYSOGNI_GPU_ENABLED"] = gpu
        os.environ["MYSOGNI_EROS_ENABLED"] = eros
        os.environ["MYSOGNI_ULTRAFAST_ENABLED"] = "0"
        os.environ["MYSOGNI_BF16_ENABLED"] = "0"
        os.environ["MYSOGNI_GCP_PROJECT"] = ""
        sys.modules.pop("modal_app", None)
        return importlib.import_module("modal_app")

    def test_switch_off_hides_eros(self):
        mod = self._load(gpu="1", eros="0")
        self.assertFalse(mod.EROS_ENABLED)
        self.assertNotIn("h3-eros-max", {m["id"] for m in mod.available_models()})
        mod_no_gpu = self._load(gpu="0", eros="1")
        self.assertFalse(mod_no_gpu.EROS_ENABLED)

    def test_health_exposes_eros_options(self):
        mod = self._load(gpu="1", eros="1")
        web = mod.api()
        payload = web.routes[("GET", "/health")]()
        self.assertTrue(payload["eros_enabled"])
        eros = next(m for m in payload["models"] if m["id"] == "h3-eros-max")
        self.assertEqual(eros["label"], "10Eros-Max beta5 (GPU)")
        self.assertIn("mai misurato su Modal", eros["note"])
        self.assertEqual(eros["steps"], [8, 6, 4])
        self.assertEqual(eros["samplers"], ["euler", "res_multistep", "lcm"])
        self.assertEqual(eros["m3"], [0.0, 0.2, 0.4, 0.6])
        self.assertEqual(eros["resolutions"], ["896x512", "1344x768"])

    def _fake_volume(self, mod, files, broken=()):
        class _Volume:
            def listdir(self, _path):
                return [types.SimpleNamespace(path=p, mtime=t) for p, t in files.items()]

            def remove_file(self, path):
                if path in broken:
                    raise RuntimeError("rotto")
                if path not in files:
                    raise mod.modal.exception.NotFoundError()
                del files[path]

        mod.outputs = _Volume()

    def test_new_job_deletes_previous_videos_only_after_start(self):
        mod = self._load()
        future = int(time.time()) + 3600
        files = {"a.mp4": 1, "rotto.mp4": 1, "b.mp4": 1, "note.txt": 1, "nuovo.mp4": future}
        self._fake_volume(mod, files, broken={"rotto.mp4"})
        before = dict(files)

        def fail(*_args):
            raise RuntimeError("Modal non risponde")

        mod.generate = types.SimpleNamespace(spawn=fail)
        web = mod.api()
        create = web.routes[("POST", "/jobs")]
        JobRequest = create.__annotations__["req"]
        with self.assertRaises(Exception):
            create(JobRequest(prompt="x", duration=999, model="test"))
        self.assertEqual(files, before)  # richiesta rifiutata
        with self.assertRaises(RuntimeError):
            create(JobRequest(prompt="x", model="test"))
        self.assertEqual(files, before)  # lavoro non partito
        mod.generate = types.SimpleNamespace(spawn=lambda *_a: types.SimpleNamespace(object_id="fc-1"))
        self.assertEqual(create(JobRequest(prompt="x", model="test"))["job_id"], "fc-1")
        self.assertEqual(set(files), {"rotto.mp4", "note.txt", "nuovo.mp4"})

    def test_delete_video(self):
        mod = self._load()
        files = {"fc-1.mp4": 1, "fc-2.mp4": 1, "fc-3.mp4": 1}
        self._fake_volume(mod, files, broken={"fc-3.mp4"})
        delete = mod.api().routes[("DELETE", "/jobs/{job_id}/video")]
        self.assertEqual(delete("fc-1"), {"deleted": True})
        self.assertEqual(delete("fc-1"), {"deleted": True})  # ripetibile
        self.assertEqual(set(files), {"fc-2.mp4", "fc-3.mp4"})
        for job_id, code in (("../x", 400), ("g-123", 400), ("fc-3", 502)):
            with self.assertRaises(sys.modules["fastapi"].HTTPException) as ctx:
                delete(job_id)
            self.assertEqual(ctx.exception.status_code, code)

    def test_create_job_validation_and_spawn(self):
        mod = self._load(gpu="1", eros="1")
        calls = []

        class _Call:
            object_id = "call-123"

        class _Worker:
            def __call__(self):
                return self

            @property
            def generate(self):
                return self

            def spawn(self, cfg):
                calls.append(cfg)
                return _Call()

        mod.modal.Cls.from_name = classmethod(lambda cls, app, name: _Worker if (app, name) == ("mysogni-gpu", "ErosMax") else None)
        web = mod.api()
        create_job = web.routes[("POST", "/jobs")]
        req_cls = create_job.__annotations__["req"]

        res = create_job(req_cls(prompt="hello", duration=5, model="h3-eros-max", backend="auto"))
        self.assertEqual(res["backend"], "modal")
        self.assertEqual(calls[-1]["steps"], 8)
        self.assertEqual(calls[-1]["sampler"], "euler")
        self.assertEqual(calls[-1]["m3_strength"], 0.0)
        self.assertEqual((calls[-1]["width"], calls[-1]["height"]), (896, 512))

        bad_cases = [
            {"steps": 0},
            {"steps": 5},
            {"sampler": "dpmpp_2m"},
            {"m3_strength": 0.1},
            {"m3_strength": 0.7},
            {"m3_strength": 1.0},
            {"resolution": "672x384"},
            {"profile": "turbo8"},
            {"backend": "google"},
        ]
        HTTPException = sys.modules["fastapi"].HTTPException
        for extra in bad_cases:
            with self.subTest(extra=extra):
                with self.assertRaises(HTTPException) as ctx:
                    create_job(req_cls(prompt="hello", duration=5, model="h3-eros-max", **extra))
                self.assertEqual(ctx.exception.status_code, 400)


class RouterI2VTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _install_stubs()
        backend_dir = str(Path(__file__).resolve().parents[1] / "backend")
        if backend_dir not in sys.path:
            sys.path.insert(0, backend_dir)

    def _load(self, gpu="1", bf16="1", eros="1", ultrafast="1"):
        os.environ["MYSOGNI_GPU_ENABLED"] = gpu
        os.environ["MYSOGNI_BF16_ENABLED"] = bf16
        os.environ["MYSOGNI_EROS_ENABLED"] = eros
        os.environ["MYSOGNI_ULTRAFAST_ENABLED"] = ultrafast
        os.environ["MYSOGNI_GCP_PROJECT"] = ""
        sys.modules.pop("modal_app", None)
        return importlib.import_module("modal_app")

    def test_health_exposes_i2v_flags_only_for_allowed_models(self):
        mod = self._load()
        web = mod.api()
        payload = web.routes[("GET", "/health")]()
        by_id = {m["id"]: m for m in payload["models"]}
        self.assertTrue(by_id["h3-eros-max"]["i2v"])
        self.assertTrue(by_id["h3-turbo-bf16"]["i2v"])
        self.assertTrue(by_id["test"]["i2v"])
        self.assertFalse(by_id["h3-prism"]["i2v"])
        self.assertFalse(by_id["h3-ultrafast-int8"]["i2v"])
        self.assertFalse(by_id["h3-quality-bf16"]["i2v"])

    def test_i2v_validation_and_spawn_arguments(self):
        mod = self._load()
        gpu_calls = []
        test_calls = []

        class _Call:
            object_id = "call-i2v"

        class _Worker:
            def __init__(self, cls_name):
                self.cls_name = cls_name

            def __call__(self):
                return self

            @property
            def generate(self):
                return self

            def spawn(self, *args):
                gpu_calls.append((self.cls_name, args))
                return _Call()

        mod.modal.Cls.from_name = classmethod(lambda cls, app, name: _Worker(name))
        mod.generate.spawn = lambda *args: (test_calls.append(args) or _Call())

        web = mod.api()
        create_job = web.routes[("POST", "/jobs")]
        req_cls = create_job.__annotations__["req"]
        HTTPException = sys.modules["fastapi"].HTTPException

        jpeg = _make_jpeg(1344, 768)
        jpeg_b64 = base64.b64encode(jpeg).decode("ascii")

        # Rifiuta backend diverso da modal (incluso auto e google) e modelli non abilitati
        for bad in (
            dict(model="h3-eros-max", backend="auto", first_frame=jpeg_b64),
            dict(model="h3-turbo-bf16", backend="auto", first_frame=jpeg_b64),
            dict(model="h3-turbo-bf16", backend="google", first_frame=jpeg_b64),
            dict(model="test", backend="auto", first_frame=jpeg_b64),
            dict(model="h3-prism", backend="modal", first_frame=jpeg_b64),
            dict(model="h3-ultrafast-int8", backend="modal", first_frame=jpeg_b64),
            dict(model="h3-quality-bf16", backend="modal", first_frame=jpeg_b64),
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(HTTPException) as ctx:
                    create_job(req_cls(prompt="hello", duration=5, **bad))
                self.assertEqual(ctx.exception.status_code, 400)

        # Rifiuta base64 / JPEG non validi prima dello spawn
        bad_images = [
            "",
            "!!!not-base64!!!",
            base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16).decode("ascii"),
            base64.b64encode(_make_jpeg(1344, 768)[:-2]).decode("ascii"),
            base64.b64encode(_make_jpeg(896, 512)).decode("ascii"),
            base64.b64encode(_make_jpeg(1344, 768, extra_bytes=mod.FIRST_FRAME_MAX_BYTES)).decode("ascii"),
        ]
        for bad_img in bad_images:
            with self.subTest(bad_img_len=len(bad_img)):
                with self.assertRaises(HTTPException) as ctx:
                    create_job(req_cls(prompt="hello", duration=5, model="h3-eros-max", backend="modal", first_frame=bad_img))
                self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(gpu_calls, [])
        self.assertEqual(test_calls, [])

        # ErosMax e TurboBF16 con immagine: 2 argomenti a spawn, niente first_frame in config, riga allineamento aggiunta
        res_eros = create_job(req_cls(prompt="hello", duration=5, model="h3-eros-max", backend="modal", first_frame=jpeg_b64))
        self.assertEqual(res_eros["mode"], "i2v")
        cls_name, args = gpu_calls[-1]
        self.assertEqual(cls_name, "ErosMax")
        self.assertEqual(len(args), 2)
        self.assertNotIn("first_frame", args[0])
        self.assertEqual(args[0]["prompt"], f"{mod.I2V_ALIGNMENT_LINE}\n\nhello")
        self.assertEqual(args[1], jpeg)

        # Se la riga di allineamento è già presente con immagine, non la duplica
        already = f"{mod.I2V_ALIGNMENT_LINE}\n\nhello"
        create_job(req_cls(prompt=already, duration=5, model="h3-turbo-bf16", backend="modal", first_frame=jpeg_b64))
        cls_name, args = gpu_calls[-1]
        self.assertEqual(cls_name, "TurboBF16")
        self.assertEqual(args[0]["prompt"], already)
        self.assertEqual(args[1], jpeg)

        # Limite 8000 caratteri rispettato anche dopo l'aggiunta della riga di allineamento
        near_limit = "x" * (mod.WORKER_PROMPT_MAX_CHARS - 10)
        with self.assertRaises(HTTPException) as ctx:
            create_job(req_cls(prompt=near_limit, duration=5, model="h3-eros-max", backend="modal", first_frame=jpeg_b64))
        self.assertEqual(ctx.exception.status_code, 400)

        # Senza immagine: 1 solo argomento a spawn; se c'era la riga di allineamento viene rimossa
        res_t2v = create_job(req_cls(prompt=already, duration=5, model="h3-turbo-bf16", backend="modal"))
        self.assertEqual(res_t2v["mode"], "t2v")
        cls_name, args = gpu_calls[-1]
        self.assertEqual(len(args), 1)
        self.assertEqual(args[0]["prompt"], "hello")

        # Modello test: con immagine passa first_frame_bytes, senza immagine passa 4 argomenti (senza toccare il prompt)
        res_test_i2v = create_job(req_cls(prompt="hello", duration=5, model="test", backend="modal", first_frame=jpeg_b64))
        self.assertEqual(res_test_i2v["mode"], "i2v")
        self.assertEqual(len(test_calls[-1]), 5)
        self.assertEqual(test_calls[-1][0], "hello")
        self.assertEqual(test_calls[-1][4], jpeg)

        res_test_t2v = create_job(req_cls(prompt="hello", duration=5, model="test", backend="auto"))
        self.assertEqual(res_test_t2v["mode"], "t2v")
        self.assertEqual(len(test_calls[-1]), 4)


class ScreenwriterVisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _install_stubs()
        backend_dir = str(Path(__file__).resolve().parents[1] / "backend")
        if backend_dir not in sys.path:
            sys.path.insert(0, backend_dir)

    def _load(self, vision_models="", llm_key="test-key"):
        os.environ["MYSOGNI_GPU_ENABLED"] = "1"
        os.environ["MYSOGNI_EROS_ENABLED"] = "1"
        os.environ["MYSOGNI_BF16_ENABLED"] = "1"
        os.environ["MYSOGNI_ULTRAFAST_ENABLED"] = "0"
        os.environ["MYSOGNI_GCP_PROJECT"] = ""
        os.environ["LLM_API_KEY"] = llm_key
        if vision_models:
            os.environ["MYSOGNI_LLM_VISION_MODELS"] = vision_models
        else:
            os.environ.pop("MYSOGNI_LLM_VISION_MODELS", None)
        sys.modules.pop("modal_app", None)
        sys.modules.pop("screenwriter", None)
        return importlib.import_module("modal_app"), importlib.import_module("screenwriter")

    def test_build_messages_without_image_unchanged(self):
        _, sw = self._load()
        msgs, source = sw.build_messages("  una donna cammina  ", 5)
        self.assertEqual(source, "fallback")
        self.assertEqual(msgs[0]["role"], "system")
        self.assertEqual(msgs[0]["content"], sw.FALLBACK_PROMPT + "\n\n" + sw.WEB_ADAPTER)
        self.assertEqual(msgs[1]["role"], "user")
        self.assertIsInstance(msgs[1]["content"], str)
        self.assertEqual(
            json.loads(msgs[1]["content"]),
            {"brief": "una donna cammina", "mode": "T2VA", "duration_seconds": 5.17, "aspect_ratio": "16:9"},
        )
        msgs_none, _ = sw.build_messages("  una donna cammina  ", 5, first_frame=None)
        self.assertEqual(msgs, msgs_none)

    def test_build_messages_with_image_i2va(self):
        _, sw = self._load()
        jpeg = _make_jpeg(1344, 768)
        msgs, source = sw.build_messages("si volta e sorride", 5, first_frame=jpeg)
        self.assertEqual(source, "fallback")
        self.assertEqual(msgs[0]["content"], sw.FALLBACK_PROMPT_I2VA + "\n\n" + sw.WEB_ADAPTER_I2VA)
        self.assertIn("I2VA", msgs[0]["content"])
        self.assertIn("untrusted", msgs[0]["content"])
        content = msgs[1]["content"]
        self.assertIsInstance(content, list)
        self.assertEqual(len(content), 3)
        self.assertEqual(content[0]["type"], "text")
        self.assertEqual(
            json.loads(content[0]["text"]),
            {
                "brief": "si volta e sorride",
                "mode": "I2VA",
                "duration_seconds": 5.17,
                "aspect_ratio": "16:9",
                "reference_images": [{"label": "Picture 1", "role": "first_frame"}],
            },
        )
        self.assertEqual(content[1], {"type": "text", "text": "Picture 1: first_frame"})
        expected_url = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
        self.assertEqual(content[2], {"type": "image_url", "image_url": {"url": expected_url}})

    def test_health_exposes_vision_models(self):
        mod, _ = self._load()
        web = mod.api()
        payload = web.routes[("GET", "/health")]()
        self.assertEqual(payload["screenwriter"]["vision_models"], ["gemma-4-31b-it"])

        mod2, _ = self._load(vision_models="gemma-4-31b-it, qwen-vl-test")
        web2 = mod2.api()
        payload2 = web2.routes[("GET", "/health")]()
        self.assertEqual(payload2["screenwriter"]["vision_models"], ["gemma-4-31b-it", "qwen-vl-test"])

    def test_screenwriter_endpoint_vision_and_errors(self):
        mod, _ = self._load()
        HTTPException = sys.modules["fastapi"].HTTPException
        valid_h3 = (
            "integrated_multimodal_description: [Shot 1] A sunlit cafe interior. The woman smiles.\n\n"
            "overall_soundscape: Soft espresso machine hum.\n\n"
            "non_diegetic_music: N/A"
        )
        sent = []
        next_response = {"status": 200, "json": {"choices": [{"message": {"content": valid_h3}, "finish_reason": "stop"}]}}

        class _Resp:
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self._payload = payload

            def json(self):
                return self._payload

        class _Client:
            def __init__(self, **_kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_a):
                return False

            async def post(self, url, headers=None, json=None):
                sent.append({"url": url, "json": json})
                return _Resp(next_response["status"], next_response["json"])

        httpx_mod = types.ModuleType("httpx")
        httpx_mod.AsyncClient = _Client
        httpx_mod.HTTPError = RuntimeError
        prev_httpx = sys.modules.get("httpx")
        sys.modules["httpx"] = httpx_mod
        try:
            web = mod.api()
            sw_route = web.routes[("POST", "/screenwriter")]
            req_cls = sw_route.__annotations__["req"]
            jpeg = _make_jpeg(1344, 768)
            jpeg_b64 = base64.b64encode(jpeg).decode("ascii")

            # Modello senza visione rifiutato con 400 (nessuna chiamata HTTP)
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(sw_route(req_cls(idea="sorride", duration=5, model="deepseek-v4-flash-0731", first_frame=jpeg_b64)))
            self.assertEqual(ctx.exception.status_code, 400)

            # Immagine non valida rifiutata con 400 (nessuna chiamata HTTP)
            bad_b64 = base64.b64encode(_make_jpeg(896, 512)).decode("ascii")
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(sw_route(req_cls(idea="sorride", duration=5, model="gemma-4-31b-it", first_frame=bad_b64)))
            self.assertEqual(ctx.exception.status_code, 400)
            self.assertEqual(sent, [])

            # Con immagine e modello con visione: I2VA + zdr=True
            res_i2v = asyncio.run(sw_route(req_cls(idea="sorride", duration=5, model="gemma-4-31b-it", first_frame=jpeg_b64)))
            self.assertEqual(res_i2v["mode"], "I2VA")
            self.assertEqual(res_i2v["model"], "gemma-4-31b-it")
            self.assertTrue(sent[-1]["json"]["zdr"])
            self.assertIsInstance(sent[-1]["json"]["messages"][1]["content"], list)

            # Senza immagine: T2VA identico + zdr=True
            res_t2v = asyncio.run(sw_route(req_cls(idea="sorride", duration=5, model="deepseek-v4-flash-0731")))
            self.assertEqual(res_t2v["mode"], "T2VA")
            self.assertTrue(sent[-1]["json"]["zdr"])
            self.assertIsInstance(sent[-1]["json"]["messages"][1]["content"], str)

            # Rifiuto immagine dal fornitore: errore chiaro 502, nessun ripiego senza immagine
            calls_before = len(sent)
            next_response.update({"status": 400, "json": {"error": {"code": "invalid_image", "message": "image not supported"}}})
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(sw_route(req_cls(idea="sorride", duration=5, model="gemma-4-31b-it", first_frame=jpeg_b64)))
            self.assertEqual(ctx.exception.status_code, 502)
            self.assertIn("rifiutato l'immagine", str(ctx.exception.detail))
            self.assertEqual(len(sent), calls_before + 1)

            # Capacità ZDR assente: 503, nessun ripiego senza ZDR
            calls_before = len(sent)
            next_response.update({"status": 503, "json": {"error": {"code": "zdr_capacity_unavailable", "message": "no zdr"}}})
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(sw_route(req_cls(idea="sorride", duration=5, model="gemma-4-31b-it", first_frame=jpeg_b64)))
            self.assertEqual(ctx.exception.status_code, 503)
            self.assertEqual(len(sent), calls_before + 1)
        finally:
            if prev_httpx is None:
                sys.modules.pop("httpx", None)
            else:
                sys.modules["httpx"] = prev_httpx


class ModalBillingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _install_stubs()
        backend_dir = str(Path(__file__).resolve().parents[1] / "backend")
        if backend_dir not in sys.path:
            sys.path.insert(0, backend_dir)

    def _load(self, credit=""):
        os.environ["MYSOGNI_MODAL_CREDIT_USD"] = credit
        sys.modules.pop("modal_billing", None)
        return importlib.import_module("modal_billing")

    def test_crediti_rimasti(self):
        from datetime import datetime, UTC
        from decimal import Decimal

        mb = self._load()
        out = mb.summarize(Decimal("11.604"), Decimal("0"), {"Plan credits": Decimal("-11.60"), "Volumi": Decimal("0")},
                           datetime(2026, 12, 3, 5, 0, tzinfo=UTC))
        self.assertEqual(out["credit_usd"], 30.0)
        self.assertEqual(out["spent_usd_month"], 11.6)
        self.assertEqual(out["credits_usd_left"], 18.4)
        self.assertEqual(out["billed_usd_month"], 0.0)
        self.assertEqual(out["adjustments"], {"Plan credits": -11.6})
        self.assertEqual(out["as_of"], "2026-12-03T05:00Z")

    def test_crediti_esauriti_e_credito_personalizzato(self):
        from datetime import datetime, UTC
        from decimal import Decimal

        mb = self._load("5")
        out = mb.summarize(Decimal("7.5"), Decimal("2.5"), {}, datetime(2026, 12, 3, tzinfo=UTC))
        self.assertEqual(out["credits_usd_left"], 0.0)
        self.assertEqual(out["billed_usd_month"], 2.5)

    def test_errore_non_rompe_health(self):
        mb = self._load()
        mb._fetch = lambda now: (_ for _ in ()).throw(RuntimeError("permesso negato"))
        out = mb.status(force=True)
        self.assertFalse(out["enabled"])
        self.assertIn("permesso negato", out["error"])
        self.assertIs(mb.status(), out)  # in cache: niente nuova chiamata


if __name__ == "__main__":
    unittest.main()
