# Android S24 Ultra — Whisper (Prompt 6)

Two options, both local-only. Whisper is speech-to-text; qwen/Ollama
LLMs are not involved and nothing is installed on the phone beyond
the apps below. Status: unverified on Brian's device — see
`docs/BRIAN-DEVICE-STEPS.txt` for the exact steps and report-back.

1. Offline: FUTO Voice Input app + its small.en model, downloaded
   inside the app. Works with no network.
2. Record-to-Legion: record on the phone, POST the audio over
   Tailscale to the Legion proxy (token auth):

   curl -H "Authorization: Bearer $WHISPER_AUTH_TOKEN" \
     -F file=@recording.wav -F model=whisper-1 \
     http://<legion-tailscale-ip>:8766/v1/audio/transcriptions

The proxy refuses non-Tailscale/non-loopback clients and binds;
the token comes from the environment only, never from git.
