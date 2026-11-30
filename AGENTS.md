# MySogni Web: istruzioni per gli agenti

Pagina web (GitHub Pages) per generare video con MiniMax H3 su GPU remote. Il piano completo è nel documento "MySogni Web – struttura e primo traguardo"; qui ci sono le regole operative.

## Regole

- Nessuna generazione su GPU, nessun cambio di piano o limite di spesa su Modal o Google Cloud senza il consenso esplicito di Valentino. Il modello `test` non usa GPU e si può collaudare liberamente. Il modello `h3-prism` esiste solo se la variabile di repository `MYSOGNI_GPU_ENABLED` vale `1`; `h3-ultrafast-int8` richiede in più `MYSOGNI_ULTRAFAST_ENABLED=1`, `h3-turbo-bf16` e `h3-quality-bf16` richiedono `MYSOGNI_BF16_ENABLED=1`, `h3-eros-max` richiede `MYSOGNI_EROS_ENABLED=1` (ognuno dopo aver scaricato i suoi pesi in mysogni-gpu). Non attivarle e non lanciare lavori GPU senza consenso.
- Nessun segreto nel repository: il repository è pubblico. Token e chiavi stanno solo nei secret di GitHub o di Modal.
- Prompt e video non vanno mai committati né scritti nei log di GitHub Actions.
- Lavora su un ramo separato e apri una pull request; `main` pubblica in automatico pagina e backend.
- Distingui sempre tra prova simulata (worker finto), prova reale e ipotesi.

- La pagina conserva nel browser gli ultimi 20 lavori (al massimo 7 giorni) e dopo un ricaricamento riprende a seguirli. Gli errori temporanei del router (rete, 5xx, prelazione) non chiudono il lavoro: la pagina riprova per 15 minuti. Il router è `nonpreemptible`.

## Mappa

- `docs/`: la pagina statica pubblicata da `.github/workflows/pages.yml`.
- `backend/modal_app.py`: router web (CPU) e worker di prova, pubblicati da `.github/workflows/deploy-modal.yml`.
- Worker GPU: repository privato `Vale717171/mysogni-gpu`, app Modal `mysogni-gpu`, classe `Generator`. Il router lo chiama per nome con `modal.Cls.from_name`; il codice PRISM non va copiato qui, perché questo repository è pubblico.
- `backend/google_backend.py`: backend Google Cloud. Esegue il lavoro Cloud Run `mysogni-turbo-bf16` (codice in mysogni-gpu) con override `JOB_ID`/`CONFIG`, legge risultato e MP4 dal bucket `<GCP_PROJECT>-results`, stima la spesa mensile in un `modal.Dict`. Con `backend: auto` usa Google solo se la variabile di repository `GCP_AUTO` vale `1` (spenta finché la lettura dei pesi su Cloud Run non è verificata), per i modelli in `MODELS` finché la stima resta sotto `GCP_BUDGET_USD` (variabile di repository, predefinito 8,5 $), poi Modal; se Google risponde con un rifiuto (`Rejected`) passa a Modal; se l'esito dell'invio è incerto (`Uncertain`: timeout, rete) NON ripiega, per evitare doppie generazioni: il router cerca l'esecuzione per `JOB_ID` e, se dopo 3 minuti non esiste, dichiara il lavoro non partito. Ogni lavoro prenota all'avvio il caso peggiore, `TASK_TIMEOUT_S` = 1800 s (uguale al `--task-timeout` del lavoro in mysogni-gpu), corretto con la durata reale alla fine; un lavoro parte solo se anche nel caso peggiore la stima resta entro il budget. Chiave del service account `mysogni-router` nel secret GitHub `GCP_ROUTER_KEY`, copiata nel secret Modal `mysogni-web-gcp`. I job Google hanno ID `g-…`. Contatore dei crediti (stima): variabile `GCP_CREDITS` = `<saldo €>@<AAAA-MM-GG>+<accredito mensile €>`; il router aggiunge un accredito il 4 di ogni mese e toglie la spesa stimata (durata × 3,9 $/h × 0,92 €/$, prenotazioni dei lavori in corso comprese) dal momento in cui vede quel saldo per la prima volta. La pagina mostra spesa del mese, crediti rimasti e costo di ogni video Google; la cifra vera resta quella della console Google. Per riallinearla basta aggiornare `GCP_CREDITS` con saldo e data nuovi.
- `backend/worker/`: segnaposto per il futuro modello UltraFast (script di Colab di MySogni).

## Contratto dell'API

- `GET /health` restituisce `{ok, gpu_enabled, models, screenwriter: {enabled, model}}`; la pagina costruisce da qui l'elenco dei modelli e delle risoluzioni.
- `POST /jobs` con `{prompt, duration, model, backend, profile?, steps?, sampler?, resolution?, m3_strength?, seed?}` restituisce `{job_id, backend, model, seed?}`. Modelli, profili, risoluzioni e opzioni ammessi stanno in `GPU_MODELS` di `backend/modal_app.py` e arrivano alla pagina da `/health`: la pagina non ha elenchi propri. `h3-eros-max` usa solo Modal (non aggiungerlo a `backend/google_backend.py`).
- `GET /jobs/{job_id}` restituisce `{status: running|done|error, ...}` e, a job concluso, i tempi misurati.
- `GET /jobs/{job_id}/video` restituisce l'MP4.
- `POST /screenwriter` con `{idea, duration, model?}` restituisce `{prompt, model, duration, prompt_source}`: prompt H3 in inglese (tre campi T2VA) scritto da un modello linguistico via Cheaper Inference. Il system prompt è quello privato di screenwriter-h3, copiato dal workflow di `mysogni-gpu` nel Volume `mysogni-private-config` e letto a ogni richiesta; se manca si usa quello di riserva in `backend/screenwriter.py` (`prompt_source: fallback`). Non copiare qui il prompt privato. Le richieste vanno sempre con `"zdr": true`. Se manca un fornitore con zero data retention risponde 503: non si ripiega mai su fornitori senza ZDR. La chiave sta nel secret GitHub `CHEAPERINFERENCE_API_KEY`, copiato nel secret Modal `mysogni-web-llm` (chiave `LLM_API_KEY`); il modello predefinito si cambia con la variabile di repository `MYSOGNI_LLM_MODEL` (predefinito `deepseek-v4-flash-0731`), gli altri scelti nella pagina con `MYSOGNI_LLM_MODELS` (id separati da virgole, predefinito `gemma-4-31b-it`); `model` fuori da questa lista dà 400. `/health` li elenca in `screenwriter.models`.

Ogni richiesta porta `Authorization: Bearer <token>`. Il token sta nel secret GitHub `MYSOGNI_API_TOKEN`, che il workflow copia nel secret Modal `mysogni-web-auth` (chiave `API_TOKEN`). Il proxy token di Modal non si usa perché blocca la richiesta preliminare CORS del browser (verificato il 17/11/2026).
