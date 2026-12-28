"""MySogni Web: router web su Modal.

Modelli:
- "test": video di prova generato con ffmpeg su CPU, gratuito; serve a collaudare il percorso.
- "h3-prism": MiniMax H3 PRISM su GPU, tramite l'app privata `mysogni-gpu` (repository Vale717171/mysogni-gpu).
  Disponibile solo se il deploy imposta MYSOGNI_GPU_ENABLED=1: è l'interruttore che autorizza la spesa GPU.

Pubblicazione: `modal deploy backend/modal_app.py` (lo fa GitHub Actions a ogni push su main).
"""

import base64
import math
import os
import re
import struct
import tempfile
import time
from pathlib import Path

import modal

APP_NAME = "mysogni-web"
GPU_APP_NAME = "mysogni-gpu"
OUTPUT_DIR = "/outputs"
ALLOWED_DURATIONS = {5, 10, 15}
PRISM_RESOLUTIONS = {"1344x768": (1344, 768), "896x512": (896, 512)}
ULTRAFAST_RESOLUTIONS = {"896x512": (896, 512), "672x384": (672, 384)}
EROS_RESOLUTIONS = {"896x512": (896, 512), "1344x768": (1344, 768)}
EROS_STEPS = [8, 6, 4]  # il primo è il predefinito
EROS_SAMPLERS = ["euler", "res_multistep", "lcm"]  # il primo è il predefinito
EROS_M3_CHOICES = [0.0, 0.2, 0.4, 0.6]  # il primo è il predefinito (spenta)
M3_CHOICES = [0.6, 1.0, 0.0]  # il primo è il predefinito
FIRST_FRAME_SIZE = (1344, 768)
FIRST_FRAME_MAX_BYTES = 3 * 1024 * 1024
FIRST_FRAME_MAX_B64 = 4_200_000
I2V_ALIGNMENT_LINE = (
    "For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced."
)
WORKER_PROMPT_MAX_CHARS = 8000
_SOF_MARKERS = frozenset({
    0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
    0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
})
ALLOWED_ORIGINS = [
    "https://vale717171.github.io",
]

# Letta in locale al deploy e copiata nell'immagine, così vale anche dentro i container.
GPU_ENABLED = os.environ.get("MYSOGNI_GPU_ENABLED", "0") == "1"
# UltraFast richiede anche i pesi nel Volume (workflow "Scarica i pesi UltraFast" in mysogni-gpu): interruttore separato.
ULTRAFAST_ENABLED = GPU_ENABLED and os.environ.get("MYSOGNI_ULTRAFAST_ENABLED", "0") == "1"
# Famiglia BF16 (UltraFast BF16 e Quality): richiede i pesi BF16 (workflow "Scarica i pesi BF16" in mysogni-gpu).
BF16_ENABLED = GPU_ENABLED and os.environ.get("MYSOGNI_BF16_ENABLED", "0") == "1"
# 10Eros-Max beta5: richiede i pesi nel Volume minimax-h3-eros-models (workflow "Scarica i pesi 10Eros-Max (solo CPU)").
EROS_ENABLED = GPU_ENABLED and os.environ.get("MYSOGNI_EROS_ENABLED", "0") == "1"

# Screenwriter: modello linguistico via Cheaper Inference (API compatibile OpenAI), sempre con zero data retention.
LLM_BASE_URL = os.environ.get("MYSOGNI_LLM_BASE_URL") or "https://api.cheaperinference.com/v1"
LLM_MODEL = os.environ.get("MYSOGNI_LLM_MODEL") or "deepseek-v4-flash-0731"
# Modelli scelti nella pagina (id di Cheaper Inference, separati da virgole); il primo è quello predefinito.
LLM_MODELS = [LLM_MODEL] + [
    name.strip() for name in (os.environ.get("MYSOGNI_LLM_MODELS") or "gemma-4-31b-it").split(",")
    if name.strip() and name.strip() != LLM_MODEL
]
# Modelli con visione per lo screenwriter I2VA (id di Cheaper Inference, separati da virgole).
LLM_VISION_MODELS = [
    name.strip() for name in (os.environ.get("MYSOGNI_LLM_VISION_MODELS") or "gemma-4-31b-it").split(",")
    if name.strip()
]

app = modal.App(APP_NAME)

outputs = modal.Volume.from_name("mysogni-web-outputs", create_if_missing=True)
# Esecuzioni e spesa mensile del backend Google Cloud.
google_store = modal.Dict.from_name("mysogni-web-google", create_if_missing=True)
GCP = {
    "MYSOGNI_GCP_PROJECT": os.environ.get("MYSOGNI_GCP_PROJECT", ""),
    "MYSOGNI_GCP_REGION": os.environ.get("MYSOGNI_GCP_REGION", "") or "europe-west4",
    "MYSOGNI_GCP_BUDGET_USD": os.environ.get("MYSOGNI_GCP_BUDGET_USD", "") or "8.5",
    "MYSOGNI_GCP_AUTO": os.environ.get("MYSOGNI_GCP_AUTO", ""),
    "MYSOGNI_GCP_CREDITS": os.environ.get("MYSOGNI_GCP_CREDITS", ""),
}
# Credito mensile del piano Modal, per calcolare i crediti rimasti (Starter con carta: 30 $).
MODAL_CREDIT = os.environ.get("MYSOGNI_MODAL_CREDIT_USD", "") or "30"
# Configurazione privata (system prompt dello screenwriter), scritta dal workflow del repository privato mysogni-gpu.
private_config = modal.Volume.from_name("mysogni-private-config", create_if_missing=True)

web_image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install("fastapi[standard]", "google-auth==2.62.2", "requests==2.34.2")
    .env(
        {
            **GCP,
            "MYSOGNI_GPU_ENABLED": "1" if GPU_ENABLED else "0",
            "MYSOGNI_ULTRAFAST_ENABLED": "1" if ULTRAFAST_ENABLED else "0",
            "MYSOGNI_BF16_ENABLED": "1" if BF16_ENABLED else "0",
            "MYSOGNI_EROS_ENABLED": "1" if EROS_ENABLED else "0",
            "MYSOGNI_LLM_BASE_URL": LLM_BASE_URL,
            "MYSOGNI_LLM_MODEL": LLM_MODEL,
            "MYSOGNI_LLM_MODELS": ",".join(LLM_MODELS),
            "MYSOGNI_LLM_VISION_MODELS": ",".join(LLM_VISION_MODELS),
            "MYSOGNI_MODAL_CREDIT_USD": MODAL_CREDIT,
        }
    )
    .add_local_file(Path(__file__).parent / "screenwriter.py", "/root/screenwriter.py")
    .add_local_file(Path(__file__).parent / "google_backend.py", "/root/google_backend.py")
    .add_local_file(Path(__file__).parent / "modal_billing.py", "/root/modal_billing.py")
)
fake_worker_image = modal.Image.debian_slim(python_version="3.12").apt_install("ffmpeg")


QUALITY_RESOLUTIONS = {"1344x768": (1344, 768), "896x512": (896, 512)}

# Catalogo dei modelli GPU: classe Modal in mysogni-gpu, risoluzioni, profili e opzioni. Il primo profilo è il predefinito.
GPU_MODELS = {
    "h3-turbo-bf16": {
        "cls": "TurboBF16", "switch": "bf16", "label": "H3 UltraFast BF16 (GPU)",
        "note": "Profili di MySogni: C = Turbo v4 8 step + M3, B = 8 step, A = 6 step. Encoder NVFP4. Mai misurato su Modal.",
        "resolutions": ULTRAFAST_RESOLUTIONS, "i2v": True,
        "profiles": [
            {"id": "turbo8-m3", "label": "C · 8 step + M3", "m3": True},
            {"id": "turbo8", "label": "B · 8 step"},
            {"id": "turbo6", "label": "A · 6 step"},
        ],
    },
    "h3-ultrafast-int8": {
        "cls": "UltraFast", "switch": "ultrafast", "label": "H3 UltraFast INT8 + M3 (GPU)",
        "note": "6 step con Turbo LoRA, M3 di default a 0,6 (su INT8 mai provata). Su Colab il profilo NVFP4 a 672×384 ha fatto 5 s in 16 s di workflow, più l'avvio a freddo.",
        "resolutions": ULTRAFAST_RESOLUTIONS, "m3": True,
    },
    "h3-prism": {
        "cls": "Generator", "switch": "gpu", "label": "H3 PRISM (GPU)",
        "note": "Misurato: 5 s a 1344×768 e 8 step in circa 3 min (circa 0,22 $) a freddo. 6 step: circa 25% di sampling in meno, qualità da confrontare.",
        "resolutions": PRISM_RESOLUTIONS, "steps": [8, 6],
    },
    "h3-quality-bf16": {
        "cls": "Quality", "switch": "bf16", "label": "H3 Quality BF16 (GPU)",
        "note": "Modello completo. Stime a 1344×768: Native 20 step circa 6 min per 5 s e 27 min per 15 s (circa 1,60 $); 40 step il doppio. Balanced 8 e Velocissima 4 usano LoRA LightX2V e solo 1344×768.",
        "resolutions": QUALITY_RESOLUTIONS,
        "profiles": [
            {"id": "native20", "label": "Quality · 20 step"},
            {"id": "native30", "label": "Quality · 30 step"},
            {"id": "native40", "label": "Quality · 40 step"},
            {"id": "balanced8", "label": "Balanced · LightX2V 8 step", "resolutions": ["1344x768"]},
            {"id": "fast4", "label": "Velocissima · LightX2V 4 step", "resolutions": ["1344x768"]},
        ],
    },
    "h3-eros-max": {
        "cls": "ErosMax", "switch": "eros", "label": "10Eros-Max beta5 (GPU)",
        "note": "BF16 con Turbo 8 step integrata, encoder NVFP4, LoRA M3 opzionale (0 oppure 0,2–0,6); mai misurato su Modal.",
        "resolutions": EROS_RESOLUTIONS, "steps": EROS_STEPS, "samplers": EROS_SAMPLERS, "m3": EROS_M3_CHOICES, "i2v": True,
    },
}
SWITCHES = {"gpu": lambda: GPU_ENABLED, "ultrafast": lambda: ULTRAFAST_ENABLED,
            "bf16": lambda: BF16_ENABLED, "eros": lambda: EROS_ENABLED}


def available_models() -> list[dict]:
    models = []
    for model_id, spec in GPU_MODELS.items():
        if not SWITCHES[spec["switch"]]():
            continue
        entry = {
            "id": model_id,
            "label": spec["label"],
            "note": spec["note"],
            "resolutions": list(spec["resolutions"]),
            "i2v": bool(spec.get("i2v")),
        }
        if spec.get("m3"):
            entry["m3"] = spec["m3"] if isinstance(spec["m3"], list) else M3_CHOICES
        if spec.get("steps"):
            entry["steps"] = spec["steps"]
        if spec.get("samplers"):
            entry["samplers"] = spec["samplers"]
        if spec.get("profiles"):
            entry["profiles"] = [
                {"id": p["id"], "label": p["label"], "resolutions": p.get("resolutions", list(spec["resolutions"])),
                 **({"m3": M3_CHOICES} if p.get("m3") else {})}
                for p in spec["profiles"]
            ]
        models.append(entry)
    models.append(
        {
            "id": "test",
            "label": "Video di prova (gratuito)",
            "note": "Barre colorate generate su CPU: serve a collaudare il percorso.",
            "resolutions": [],
            "i2v": True,
        }
    )
    return models


def _jpeg_dimensions(data: bytes) -> tuple[int, int]:
    """Legge (width, height) dall'header SOF di un JPEG e verifica SOI/EOI."""
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        raise ValueError("L'immagine deve essere un JPEG valido")
    if not data.rstrip(b"\x00\r\n\t ").endswith(b"\xff\xd9"):
        raise ValueError("Immagine JPEG troncata o non valida")
    pos = 2
    end = len(data)
    while pos < end:
        if data[pos] != 0xFF:
            raise ValueError("Immagine JPEG corrotta")
        while pos < end and data[pos] == 0xFF:
            pos += 1
        if pos >= end:
            break
        marker = data[pos]
        pos += 1
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            continue
        if marker in (0xD9, 0xDA):
            break
        if pos + 2 > end:
            raise ValueError("Immagine JPEG troncata")
        seg_len = struct.unpack(">H", data[pos:pos + 2])[0]
        if seg_len < 2 or pos + seg_len > end:
            raise ValueError("Immagine JPEG con segmento non valido")
        if marker in _SOF_MARKERS:
            if seg_len < 7:
                raise ValueError("Immagine JPEG con intestazione SOF non valida")
            height, width = struct.unpack(">HH", data[pos + 3:pos + 7])
            return width, height
        pos += seg_len
    raise ValueError("Immagine JPEG senza intestazione dimensioni")


def decode_first_frame(encoded: str) -> bytes:
    """Decodifica e verifica un'immagine JPEG base64 1344x768 entro 3 MB."""
    if not isinstance(encoded, str) or not encoded.strip():
        raise ValueError("Immagine non valida")
    cleaned = encoded.strip()
    if len(cleaned) > FIRST_FRAME_MAX_B64:
        raise ValueError("Immagine troppo grande: massimo 3 MB")
    try:
        raw = base64.b64decode(cleaned, validate=True)
    except Exception:
        raise ValueError("Immagine base64 non valida")
    if not raw:
        raise ValueError("Immagine vuota")
    if len(raw) > FIRST_FRAME_MAX_BYTES:
        raise ValueError("Immagine troppo grande: massimo 3 MB")
    size = _jpeg_dimensions(raw)
    if size != FIRST_FRAME_SIZE:
        raise ValueError(f"L'immagine deve essere {FIRST_FRAME_SIZE[0]}×{FIRST_FRAME_SIZE[1]} (ricevuta {size[0]}×{size[1]})")
    return raw


def apply_i2v_alignment(prompt: str, is_i2v: bool) -> str:
    """Aggiunge o rimuove la riga di allineamento I2V in un solo punto (modelli GPU)."""
    text = prompt.strip()
    if is_i2v:
        if I2V_ALIGNMENT_LINE not in text:
            text = f"{I2V_ALIGNMENT_LINE}\n\n{text}"
        if len(text) > WORKER_PROMPT_MAX_CHARS:
            raise ValueError(
                f"Prompt troppo lungo con la riga di allineamento I2V ({len(text)} caratteri, massimo {WORKER_PROMPT_MAX_CHARS})"
            )
        return text
    if I2V_ALIGNMENT_LINE in text:
        text = re.sub(
            rf"(?:^|\n)[ \t]*{re.escape(I2V_ALIGNMENT_LINE)}[ \t]*(?:\n+|$)",
            "\n",
            text,
        ).strip()
        if not text:
            raise ValueError("Il prompt non può contenere solo la riga di allineamento I2V")
    return text


@app.function(image=fake_worker_image, volumes={OUTPUT_DIR: outputs}, timeout=600)
def generate(prompt: str, duration: int, model: str, seed: int | None, first_frame: bytes | None = None) -> dict:
    """Video di prova: nessuna GPU. Con first_frame usa l'immagine come contenuto del video."""
    import subprocess

    started = time.time()
    call_id = modal.current_function_call_id()
    out_path = Path(OUTPUT_DIR) / f"{call_id}.mp4"
    mode = "i2v" if first_frame is not None else "t2v"

    if first_frame is not None:
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
                tmp.write(first_frame)
                tmp_path = Path(tmp.name)
            subprocess.run(
                [
                    "ffmpeg", "-y", "-loglevel", "error",
                    "-loop", "1", "-i", str(tmp_path),
                    "-t", str(duration), "-vf", "scale=672:384", "-r", "24",
                    "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "veryfast",
                    str(out_path),
                ],
                check=True,
            )
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
    else:
        subprocess.run(
            [
                "ffmpeg", "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", f"testsrc2=duration={duration}:size=384x384:rate=24",
                "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "veryfast",
                str(out_path),
            ],
            check=True,
        )
    outputs.commit()

    return {
        "fake": True,
        "model": "test",
        "mode": mode,
        "duration": duration,
        "seed": seed,
        "bytes": out_path.stat().st_size,
        "timings": {"total_s": round(time.time() - started, 2)},
    }


def _delete_outputs_before(started: float) -> None:
    """Cancella i video già presenti quando è arrivata la richiesta del nuovo lavoro.

    Usa l'API del Volume e non la cartella montata, che senza reload() può non vedere i file scritti dai worker.
    Un errore qui non deve far fallire un lavoro già partito: i file rimasti spariscono al lavoro successivo.
    """
    try:
        for entry in outputs.listdir("/"):
            if entry.path.endswith(".mp4") and entry.mtime < int(started):
                try:
                    outputs.remove_file(entry.path)
                except Exception as exc:  # già cancellato, o errore su un solo file: si prosegue con gli altri
                    print(f"Video non cancellato: {type(exc).__name__}")
    except Exception as exc:
        print(f"Pulizia dei video non riuscita: {type(exc).__name__}")


# Autenticazione: token bearer custodito nel secret Modal "mysogni-web-auth" (chiave API_TOKEN).
# Il proxy token di Modal non si usa qui perché blocca la richiesta preliminare CORS del browser.
@app.function(
    image=web_image,
    volumes={OUTPUT_DIR: outputs, "/config": private_config},
    secrets=[modal.Secret.from_name("mysogni-web-auth"), modal.Secret.from_name("mysogni-web-llm"),
             modal.Secret.from_name("mysogni-web-gcp"), modal.Secret.from_name("mysogni-web-billing")],
    timeout=120,
    # Router non prelazionabile: una prelazione a metà richiesta dava "500 Container terminated due to preemption".
    # Costa 3 volte la tariffa CPU/RAM, su un router che consuma centesimi al mese.
    nonpreemptible=True,
)
@modal.concurrent(max_inputs=20)
@modal.asgi_app(label="mysogni-web-api")
def api():
    import hmac

    import google_backend
    import modal_billing

    google = google_backend.Google(google_store)
    import random

    from fastapi import Depends, FastAPI, Header, HTTPException
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.responses import FileResponse
    from pydantic import BaseModel, Field

    expected = os.environ.get("API_TOKEN", "")

    def check_token(authorization: str = Header(default="")):
        supplied = authorization.removeprefix("Bearer ").strip()
        if not expected or not hmac.compare_digest(supplied.encode(), expected.encode()):
            raise HTTPException(401, "Token mancante o non valido")

    web = FastAPI(title="MySogni Web", docs_url=None, redoc_url=None, dependencies=[Depends(check_token)])
    web.add_middleware(
        CORSMiddleware,
        allow_origins=ALLOWED_ORIGINS,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type", "Authorization"],
    )

    class JobRequest(BaseModel):
        prompt: str = Field(min_length=1, max_length=8000)
        duration: int = 5
        model: str = "test"
        backend: str = "auto"
        resolution: str | None = None
        m3_strength: float | None = None
        profile: str | None = None
        steps: int | None = None
        sampler: str | None = None
        seed: int | None = None
        first_frame: str | None = None

    class ScreenwriterRequest(BaseModel):
        idea: str = Field(min_length=1, max_length=4000)
        duration: int = 5
        model: str | None = None  # uno di LLM_MODELS (o LLM_VISION_MODELS con immagine); assente = predefinito
        first_frame: str | None = None

    llm_key = os.environ.get("LLM_API_KEY", "").strip()
    if llm_key == "unset":  # segnaposto scritto dal workflow quando manca il secret GitHub
        llm_key = ""

    @web.get("/health")
    def health():
        return {
            "ok": True,
            "gpu_enabled": GPU_ENABLED,
            "ultrafast_enabled": ULTRAFAST_ENABLED,
            "bf16_enabled": BF16_ENABLED,
            "eros_enabled": EROS_ENABLED,
            "models": available_models(),
            "screenwriter": {
                "enabled": bool(llm_key),
                "model": LLM_MODEL,
                "models": LLM_MODELS,
                "vision_models": LLM_VISION_MODELS,
                "prompt": _prompt_source(),
            },
            "google": {
                "enabled": google_backend.enabled(),
                "region": google_backend.REGION,
                "models": sorted(google_backend.MODELS),
                "budget_usd": google_backend.BUDGET_USD,
                "auto": google_backend.AUTO,
                "credits_eur_left": google.credits_left() if google_backend.enabled() else None,
                "spent_usd_month": google.spent_usd() if google_backend.enabled() else 0,
            },
            # Spesa del mese e crediti rimasti su Modal, dalla fatturazione di Modal (cache di 5 minuti).
            "modal_billing": modal_billing.status(),
        }

    def _reload_config() -> None:
        try:
            private_config.reload()
        except Exception:
            pass  # fuori da Modal (prove locali) o Volume non ancora popolato: si usa il prompt di riserva

    def _prompt_source() -> str:
        from screenwriter import system_prompt

        _reload_config()
        return system_prompt()[1]

    @web.post("/screenwriter")
    async def screenwriter(req: ScreenwriterRequest):
        import httpx
        from screenwriter import build_messages, clean_output

        if req.duration not in ALLOWED_DURATIONS:
            raise HTTPException(400, f"Durata non ammessa: {req.duration}")
        if not llm_key:
            raise HTTPException(503, "Screenwriter non configurato: manca la chiave di Cheaper Inference")

        first_frame_bytes = None
        if req.first_frame is not None:
            try:
                first_frame_bytes = decode_first_frame(req.first_frame)
            except ValueError as exc:
                raise HTTPException(400, str(exc))
            if not LLM_VISION_MODELS:
                raise HTTPException(503, "Nessun modello con visione configurato per lo screenwriter")
            model = req.model or LLM_VISION_MODELS[0]
            if model not in LLM_VISION_MODELS:
                raise HTTPException(400, f"Il modello {model} non supporta la visione dell'immagine")
        else:
            model = req.model or LLM_MODEL
            if model not in LLM_MODELS:
                raise HTTPException(400, f"Modello dello screenwriter non ammesso: {model}")

        try:
            await private_config.reload.aio()
        except Exception:
            pass
        messages, prompt_source = build_messages(req.idea, req.duration, first_frame=first_frame_bytes)
        body = {
            "model": model,
            "messages": messages,
            "temperature": 0.7,
            "max_tokens": 8000,
            "zdr": True,  # zero data retention: solo fornitori che non conservano richieste e risposte
        }
        try:
            async with httpx.AsyncClient(timeout=100) as client:
                r = await client.post(
                    f"{LLM_BASE_URL}/chat/completions",
                    headers={"Authorization": f"Bearer {llm_key}"},
                    json=body,
                )
        except httpx.HTTPError:
            raise HTTPException(502, "Cheaper Inference non raggiungibile o troppo lento")
        if r.status_code != 200:
            code, message = "", ""
            try:
                error = r.json().get("error") or {}
                code = str(error.get("code") or error.get("type") or "")
                message = str(error.get("message") or "")
            except Exception:
                pass
            if code == "zdr_capacity_unavailable":
                raise HTTPException(
                    503, f"Nessun fornitore con zero data retention disponibile ora per {model}: riprova più tardi"
                )
            if first_frame_bytes is not None and (
                r.status_code in (400, 415, 422)
                or any(tok in (code + " " + message).lower() for tok in ("image", "vision", "multimodal"))
            ):
                raise HTTPException(
                    502,
                    f"Il fornitore ha rifiutato l'immagine per {model} ({r.status_code} {code}): {message[:200]}".strip(),
                )
            raise HTTPException(502, f"Cheaper Inference ha risposto {r.status_code} {code}: {message[:200]}".strip())
        raw, finish = "", None
        try:
            choice = r.json()["choices"][0]
            raw, finish = choice["message"].get("content") or "", choice.get("finish_reason")
            prompt = clean_output(raw, req.duration, finish)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            # La risposta grezza torna solo al browser di chi l'ha chiesta (non viene scritta nei log),
            # così si può leggere cosa ha prodotto il modello e, se serve, usarla a mano.
            raise HTTPException(
                502,
                {"message": f"Risposta del modello non utilizzabile: {exc}", "finish_reason": finish,
                 "raw": raw[:12000] if isinstance(raw, str) else None},
            )
        return {
            "prompt": prompt,
            "model": model,
            "duration": req.duration,
            "prompt_source": prompt_source,
            "mode": "I2VA" if first_frame_bytes is not None else "T2VA",
        }

    @web.post("/jobs")
    def create_job(req: JobRequest):
        started = time.time()
        models = available_models()
        entry = next((m for m in models if m["id"] == req.model), None)
        if entry is None:
            raise HTTPException(400, f"Modello non disponibile: {req.model}")
        if req.duration not in ALLOWED_DURATIONS:
            raise HTTPException(400, f"Durata non ammessa: {req.duration}")
        if req.backend not in {"auto", "modal", "google"}:
            raise HTTPException(400, f"Backend non valido: {req.backend}")
        if req.seed is not None and not 0 <= req.seed < 2**63:
            raise HTTPException(400, "Seed non valido")
        first_frame_bytes = None
        if req.first_frame is not None:
            if req.backend != "modal":
                raise HTTPException(400, "Immagine -> video disponibile solo con backend Modal")
            if not entry.get("i2v"):
                raise HTTPException(400, f"Il modello {req.model} non supporta immagine -> video")
            try:
                first_frame_bytes = decode_first_frame(req.first_frame)
            except ValueError as exc:
                raise HTTPException(400, str(exc))
        mode = "i2v" if first_frame_bytes is not None else "t2v"

        if req.model == "test":
            if first_frame_bytes is not None:
                call = generate.spawn(req.prompt, req.duration, req.model, req.seed, first_frame_bytes)
            else:
                call = generate.spawn(req.prompt, req.duration, req.model, req.seed)
            _delete_outputs_before(started)
            return {"job_id": call.object_id, "backend": "modal", "model": "test", "mode": mode}

        spec = GPU_MODELS[req.model]
        try:
            gpu_prompt = apply_i2v_alignment(req.prompt, is_i2v=first_frame_bytes is not None)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        config = {"prompt": gpu_prompt, "duration": req.duration}
        profile = None
        if entry.get("profiles"):
            profiles = {p["id"]: p for p in entry["profiles"]}
            profile = profiles.get(req.profile or entry["profiles"][0]["id"])
            if profile is None:
                raise HTTPException(400, f"Profilo non ammesso: {req.profile}")
            config["profile"] = profile["id"]
        elif req.profile:
            raise HTTPException(400, "Questo modello non ha profili")
        resolutions = profile["resolutions"] if profile else entry["resolutions"]
        resolution = req.resolution or resolutions[0]
        if resolution not in resolutions:
            raise HTTPException(400, f"Risoluzione non ammessa: {resolution}")
        config["width"], config["height"] = (int(v) for v in resolution.split("x"))
        m3_choices = (profile or entry).get("m3")
        if m3_choices:
            m3 = m3_choices[0] if req.m3_strength is None else req.m3_strength
            if not math.isfinite(m3):
                raise HTTPException(400, "Intensità M3 non valida")
            if req.model == "h3-eros-max":
                if m3 != 0 and not 0.2 <= m3 <= 0.6:
                    raise HTTPException(400, "Intensità M3 10Eros: 0 oppure da 0,2 a 0,6")
            elif not 0 <= m3 <= 2:
                raise HTTPException(400, "Intensità M3: da 0 a 2")
            config["m3_strength"] = m3
        elif req.m3_strength:
            raise HTTPException(400, "La LoRA M3 non è prevista per questo modello o profilo")
        if entry.get("steps"):
            steps = entry["steps"][0] if req.steps is None else req.steps
            if steps not in entry["steps"]:
                raise HTTPException(400, f"Step non ammessi: {steps}")
            config["steps"] = steps
        elif req.steps is not None:
            raise HTTPException(400, "Questo modello non ha la scelta degli step")
        if entry.get("samplers"):
            sampler = entry["samplers"][0] if req.sampler is None else req.sampler
            if sampler not in entry["samplers"]:
                raise HTTPException(400, f"Sampler non ammesso: {sampler}")
            config["sampler"] = sampler
        elif req.sampler:
            raise HTTPException(400, "Questo modello non ha la scelta del sampler")
        limit = 2**31 if req.model == "h3-prism" else 2**32
        if req.seed is not None and req.seed >= limit:
            raise HTTPException(400, f"Seed: da 0 a {limit - 1}")
        config["seed"] = req.seed if req.seed is not None else random.randrange(limit)
        # Google: solo i modelli portati su Cloud Run; "auto" lo preferisce (se GCP_AUTO=1) finché c'è budget.
        google_ok = google_backend.enabled() and req.model in google_backend.MODELS
        if req.backend == "google":
            if not google_ok:
                raise HTTPException(400, "Google Cloud non disponibile per questo modello")
            if not google.has_budget():
                raise HTTPException(400, f"Budget mensile Google esaurito (stima {google.spent_usd()} $)")
        if req.backend == "google" or (req.backend == "auto" and google_backend.AUTO and google_ok and google.has_budget()):
            try:
                job_id = google.start(config)
                _delete_outputs_before(started)
                return {"job_id": job_id, "backend": "google", "model": req.model, "seed": config["seed"]}
            except google_backend.Uncertain as exc:
                # Esito ignoto: niente ripiego su Modal (rischio di doppia generazione). La pagina segue il lavoro
                # e il router lo ritrova tra le esecuzioni, oppure lo dichiara non partito dopo qualche minuto.
                return {"job_id": str(exc), "backend": "google", "model": req.model, "seed": config["seed"],
                        "uncertain": True}
            except google_backend.Rejected as exc:
                if req.backend == "google":
                    raise HTTPException(502, str(exc)[:400])
                # "auto": rifiuto esplicito di Google (GPU, quota, tetto di spesa, credenziali): si passa a Modal.
        worker = modal.Cls.from_name(GPU_APP_NAME, spec["cls"])
        if first_frame_bytes is not None:
            call = worker().generate.spawn(config, first_frame_bytes)
        else:
            call = worker().generate.spawn(config)
        _delete_outputs_before(started)
        return {"job_id": call.object_id, "backend": "modal", "model": req.model, "seed": config["seed"], "mode": mode}

    @web.get("/jobs/{job_id}")
    def job_status(job_id: str):
        if job_id.startswith("g-"):
            if not google_backend.enabled():
                raise HTTPException(404, "Job non trovato")
            try:
                return google.status(job_id)
            except Exception as exc:
                raise HTTPException(502, str(exc)[:300])
        try:
            call = modal.FunctionCall.from_id(job_id)
        except Exception:
            raise HTTPException(404, "Job non trovato")
        try:
            result = call.get(timeout=0)
        except (TimeoutError, modal.exception.TimeoutError):
            return {"status": "running"}
        except modal.exception.OutputExpiredError:
            return {"status": "expired"}
        except Exception as exc:  # errore nel worker
            return {"status": "error", "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
        return {"status": "done", **result}

    @web.get("/jobs/{job_id}/video")
    def job_video(job_id: str):
        if not job_id.replace("-", "").isalnum():
            raise HTTPException(400, "ID non valido")
        if job_id.startswith("g-"):
            path = Path("/tmp") / f"{job_id}.mp4"
            if not path.exists() and not (google_backend.enabled() and google.video(job_id, str(path))):
                raise HTTPException(404, "Video non disponibile")
            return FileResponse(path, media_type="video/mp4", filename=f"mysogni-{job_id}.mp4")
        outputs.reload()
        path = Path(OUTPUT_DIR) / f"{job_id}.mp4"
        if not path.exists():
            raise HTTPException(404, "Video non disponibile")
        return FileResponse(path, media_type="video/mp4", filename=f"mysogni-{job_id}.mp4")

    @web.delete("/jobs/{job_id}/video")
    def delete_video(job_id: str):
        """Chiamato dalla pagina quando si preme "Scarica il video". Solo Modal: i video Google stanno nel bucket."""
        if not job_id.replace("-", "").isalnum():
            raise HTTPException(400, "ID non valido")
        if job_id.startswith("g-"):
            raise HTTPException(400, "Cancellazione disponibile solo per i video su Modal")
        try:
            outputs.remove_file(f"{job_id}.mp4")
        except (FileNotFoundError, modal.exception.NotFoundError):
            pass  # già cancellato
        except Exception as exc:
            raise HTTPException(502, f"Cancellazione non riuscita ({type(exc).__name__})")
        return {"deleted": True}

    return web
