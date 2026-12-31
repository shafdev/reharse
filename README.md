# Rehearse

Rehearse is a voice and text chat app for interview practice. FastAPI serves the browser UI and API from the same origin.

## Run from the checkout

1. Start PostgreSQL with `docker compose up -d --wait postgres`, or set `DATABASE_URL` to your existing PostgreSQL instance.
2. If you need an environment file, copy `.env.example` to `.env`. Set `SUPABASE_URL` and `SUPABASE_PUBLISHABLE_KEY`, then create the demo account as described below.
3. Run `uv run uvicorn app.main:app --env-file .env --port 8000`. Open [http://localhost:8000](http://localhost:8000).
4. Sign in with the demo account. Open **Settings**, enter the **OpenAI base URL** and its **API key**, and choose **Save settings**. Go back to chat to type a message or connect the microphone.

Settings offers OpenAI, DeepSeek, and any additional endpoints configured by the server operator. Set `OPENAI_BASE_URL` and `OPENAI_MODEL` to choose the default. Add other OpenAI-compatible endpoints with `OPENAI_ENDPOINT_MODELS`, a JSON object mapping base URLs to model IDs. The server checks the selected URL before forwarding the key.

## Dedicated application log on the VM

For the existing `rehearse.service` user unit, run these commands once as the service
owner from the checkout on the VM. Install `logrotate` first if it is missing
(`sudo apt-get install logrotate`).

```bash
bash scripts/setup-rehearse-logs.sh
# Wait until active interviews have ended before restarting.
systemctl --user restart rehearse.service
systemctl --user is-active rehearse.service rehearse-logrotate.timer
tail -n 50 -F ~/.local/state/rehearse/rehearse.log
```

The systemd drop-in sends the service's standard output and error to the same private
file. This includes Rehearse events, Uvicorn access logs, startup output and tracebacks.
The file survives deployments. The journal can still show service lifecycle events.
PostgreSQL and the reverse proxy run as separate services. Local terminal runs keep
their console output.

The user timer checks every 15 minutes. It rotates daily or when the file exceeds
10 MiB at a check and keeps five compressed archives. This is a threshold, not a hard
disk quota. Rotation uses `copytruncate` so the server can keep writing without
a restart. A line written between copying and truncation can be lost.

## Trace a stalled interview

At the default `LOG_LEVEL=INFO`, each `app.interview` entry includes the interview UUID,
a trace ID for one voice connection or HTTP request, and a voice turn counter. Voice turn 0
covers setup and the opening question. Reconnecting starts a fresh trace.

```bash
logs="$HOME/.local/state/rehearse"
grep -F 'app.interview:' "$logs/rehearse.log" | tail -n 60
tail -n 100 -F "$logs/rehearse.log" | grep --line-buffered -F 'trace=REPLACE_ME '
zgrep -F 'trace=REPLACE_ME ' "$logs"/rehearse.log.*.gz
```

Use the first command to find a trace ID. Substitute it in the second command to follow
one connection or in the third to search older archives. Search for `interview=<uuid>`
to include reconnects, text and feedback.
A normal voice answer goes through speech recognition (`stt`), context loading, model
generation, saving, speech output and browser playback. Durations are in milliseconds.
`model.first_token` measures time to the first text returned by the provider.

- `microphone.no_data` means the server received no WebSocket messages for 15 seconds
  while listening. A silent microphone normally still sends frames.
- `model.slow`, `save.slow` and `tts.slow` warn once after 15 seconds in a stage.
  TTS timing is per chunk. These warnings leave the operation running.
- `playback.slow` means the browser has yet to acknowledge playback 45 seconds after
  audio transmission. Long replies can also cause this. Check for `control.pause`,
  `playback.failed`, a disconnect, or a later `playback.completed`.
- `*.failed` events include safe error metadata when available. The interview logger
  omits transcript text, audio, API keys, access tokens and raw provider exceptions.

## End an interview and review your answers

Select **End interview** in a voice or text interview. Review any final draft or speech
transcription, submit or discard it, or choose **Continue** to keep practising. Completing
the interview makes the transcript read-only. Each review sends the questions and answers
to your selected model provider using the saved credential. The evaluator gets neither raw
audio nor attached documents. This is an assessment of the transcript, including any
transcription errors. The app cannot independently verify model judgments or suggested rewrites.

Each preset has four criteria with four levels each. An assessed criterion must cite a
verbatim excerpt from your answer. Click an answer link to jump to the transcript. Criteria
without evidence are excluded. Reopening the result from history reuses the saved report.
**Retry feedback** makes a new attempt after failure. An empty interview needs no model call.
The configured provider must support chat completions with JSON object output.

The overall practice score appears after at least two substantive answers and three
assessed criteria. Rehearse divides the points earned by the maximum available on the
assessed criteria and rounds once to a whole percentage. Each criterion counts equally.
For example, 3 + 2 + 2 + 2 gives 9 out of 16, or 56%. A criterion with too little
evidence is excluded. Expand a criterion to see the four levels, rationale and evidence.
The practice score is an AI estimate based on the transcript. It does not predict a hiring
decision. Set `SHOW_OVERALL_FEEDBACK_SCORE=false` to hide the percentage. The display
setting applies to saved reports too. Existing grades are preserved.

### Checking the scoring rubric

The opt-in calibration test uses three synthetic answer pairs per interview type and repeats
each pair three times. Running it makes **36 billable requests** using the server's configured
`OPENAI_BASE_URL`, `OPENAI_MODEL` and `OPENAI_API_KEY`. Run
`RUN_FEEDBACK_CALIBRATION=1 python -m pytest -s tests/test_feedback_calibration.py`
only with an approved test endpoint. It checks that the examples improve in order and that
each rating varies by at most one point across runs. Compare the outputs with your own ratings
when checking how well the evaluator matches your expectations. These synthetic checks alone do not establish grading accuracy.

## Interview materials

Attach up to five PDF, DOCX, Markdown or UTF-8 text files in **New interview**.
The interview starts with its preset question. Upload and extraction run in the background.
Select the file status beside the interview title to see progress, replace a failed file or
remove a document. Choose **Done** to apply edits. Scanned PDFs need OCR first.

Each file can be up to 10 MiB. The extracted text budget is 24,000 UTF-8 bytes across the
interview. Each new voice or text request includes the ready files in full, with the latest
complete exchanges that fit the 48,000-byte request budget. Large documents fail with an
explanation. A file becoming ready or being removed affects the next request only.

Rehearse temporarily queues uploads in PostgreSQL, clears the original bytes after parsing,
and keeps the extracted text with the interview. Ready text and filenames go to the selected
model provider. Removing a file stops future inclusion. Previously generated replies stay in
the transcript. Archiving hides the interview and retains its data.

Install the project dependencies and restart the API. Startup applies the additive database
schema and launches one queue consumer across server processes. Extraction runs in a separate
process, with a 25-second timeout per file. No separate worker command is needed.

## Set up an Ubuntu or Debian GCP VM

After cloning the repository, run this on the VM as your regular SSH user with sudo access.

```bash
cd ~/rehearse
./scripts/setup-vm.sh
```

The script installs uv and the Python dependencies, including CPU-only PyTorch. It starts the bundled PostgreSQL container when you use the default `DATABASE_URL`. Set a different `DATABASE_URL` in `.env` before running the script to use your own database.

On the first run, enter the Supabase project URL and publishable key when prompted. Create your demo account in Supabase as described below. Google Cloud speech uses the VM's Application Default Credentials. If you select ElevenLabs in `.env`, the script prompts for any missing ElevenLabs credentials. Later runs reuse the saved settings and PostgreSQL data.

Uvicorn runs in the foreground on the VM's loopback address. To open Rehearse on your computer, connect from a local terminal with port forwarding, then run the script in that session.

```bash
gcloud compute ssh VM_NAME --zone ZONE -- -L 8000:127.0.0.1:8000
```

Open [http://localhost:8000](http://localhost:8000) on your computer. For a shareable demo URL, follow the HTTPS deployment section below.

## Set up invite-only access

1. In your Supabase project, enable email/password sign-in and turn off **Allow new users to sign up** and **Allow anonymous sign-ins**.
2. In **Authentication → Users**, add a user with an email and password. Confirm the email for the account you create. Give the reviewer the demo URL and those credentials.
3. Configure the Supabase project URL in `SUPABASE_URL` and its `sb_publishable_…` key in `SUPABASE_PUBLISHABLE_KEY`. Rehearse sends passwords directly to Supabase and verifies the returned access token before opening chat or voice.

Rehearse keeps the Supabase access token for the browser tab. After it expires, sign in again. Give reviewers separate accounts if their conversation histories should stay private from each other. Browsers signed in to the same account share that account’s history. [Supabase Auth configuration](https://supabase.com/docs/guides/auth/general-configuration) · [Creating a user](https://supabase.com/docs/reference/javascript/auth-admin-createuser)

## Deploy the demo

Run Uvicorn from the checkout behind an HTTPS endpoint that forwards WebSockets. Use `--host 0.0.0.0` and the port assigned by the host. Set `DATABASE_URL`, `SUPABASE_URL`, and `SUPABASE_PUBLISHABLE_KEY` in the deployment environment. If a reverse proxy terminates TLS, preserve the public Host header and configure Uvicorn to trust the proxy’s forwarded scheme. The browser sends the model key over HTTPS when saving Settings. Text and voice use the saved credential on the server. Local loopback URLs also work.

Text chat starts with PostgreSQL and a visitor’s model API key. Voice calls use the deployer’s configured speech providers.

### Saved model API keys

**Save settings** stores one encrypted model API key and its selected base URL per verified Supabase account in PostgreSQL. Rehearse creates the table on startup. The key survives reloads, logouts and server restarts. Everyone with the same account can use, replace or clear its key. Give reviewers separate accounts to keep their keys and history separate. A different endpoint requires its own key and replaces the previous selection.

The browser gets a credential ID and endpoint on sign-in. Only the backend decrypts the saved key for the selected provider. **Clear key** deletes the saved credential for future requests and disconnects voice in that tab. Existing voice sessions on other devices can continue until disconnected. Revoke a compromised key with the provider.

For a single VM, the first save creates a private encryption key at `~/.local/share/rehearse/model-key.fernet` under the service user's home. Keep that file across deployments and back it up securely, separately from PostgreSQL. For multiple hosts or ephemeral containers, set the same `MODEL_KEY_ENCRYPTION_KEY` on each server before first use. Generate it once with `python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'` and store it in the deployment's secret manager. If moving from the file to a secret manager, use the existing file value. Losing or changing the encryption key makes existing credentials unreadable.

## Configure speech providers

`STT_PROVIDER` and `TTS_PROVIDER` each accept `gcp` or `elevenlabs`. Both default to Google Cloud, which uses Application Default Credentials and requires the corresponding Speech-to-Text or Text-to-Speech API.

To use ElevenLabs for both, add these values to the backend environment and restart Uvicorn.

```dotenv
STT_PROVIDER=elevenlabs
TTS_PROVIDER=elevenlabs
ELEVENLABS_API_KEY=your_elevenlabs_api_key
ELEVENLABS_VOICE_ID=your_elevenlabs_voice_id
```

Use an ElevenLabs key with access to the selected speech APIs. The voice ID is required for ElevenLabs TTS. Defaults are `scribe_v2_realtime` for recognition and `eleven_flash_v2_5` for synthesis. Override them with `ELEVENLABS_STT_MODEL` and `ELEVENLABS_TTS_MODEL`. Rehearse uses the saved model API key from Settings for chat replies. [ElevenLabs realtime speech recognition](https://elevenlabs.io/docs/api-reference/speech-to-text/v-1-speech-to-text-realtime) · [ElevenLabs speech synthesis](https://elevenlabs.io/docs/api-reference/text-to-speech/convert/)
