"""Test unitari per il router mysogni-web (eseguibili offline senza dipendenze esterne)."""

import base64
import importlib
import os
import struct
import sys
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

        # ErosMax e TurboBF16 con immagine: 2 argomenti a spawn, niente first_frame in config
        res_eros = create_job(req_cls(prompt="hello", duration=5, model="h3-eros-max", backend="modal", first_frame=jpeg_b64))
        self.assertEqual(res_eros["mode"], "i2v")
        cls_name, args = gpu_calls[-1]
        self.assertEqual(cls_name, "ErosMax")
        self.assertEqual(len(args), 2)
        self.assertNotIn("first_frame", args[0])
        self.assertEqual(args[1], jpeg)

        res_bf16 = create_job(req_cls(prompt="hello", duration=5, model="h3-turbo-bf16", backend="modal", first_frame=jpeg_b64))
        self.assertEqual(res_bf16["mode"], "i2v")
        cls_name, args = gpu_calls[-1]
        self.assertEqual(cls_name, "TurboBF16")
        self.assertEqual(len(args), 2)
        self.assertNotIn("first_frame", args[0])
        self.assertEqual(args[1], jpeg)

        # Senza immagine: 1 solo argomento a spawn
        res_t2v = create_job(req_cls(prompt="hello", duration=5, model="h3-turbo-bf16", backend="modal"))
        self.assertEqual(res_t2v["mode"], "t2v")
        cls_name, args = gpu_calls[-1]
        self.assertEqual(len(args), 1)

        # Modello test: con immagine passa first_frame_bytes, senza immagine passa 4 argomenti
        res_test_i2v = create_job(req_cls(prompt="hello", duration=5, model="test", backend="modal", first_frame=jpeg_b64))
        self.assertEqual(res_test_i2v["mode"], "i2v")
        self.assertEqual(len(test_calls[-1]), 5)
        self.assertEqual(test_calls[-1][4], jpeg)

        res_test_t2v = create_job(req_cls(prompt="hello", duration=5, model="test", backend="auto"))
        self.assertEqual(res_test_t2v["mode"], "t2v")
        self.assertEqual(len(test_calls[-1]), 4)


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
