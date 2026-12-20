# Prompt 7 Basalt Trial Status Report

## Evidence Inventory

### DLL Presence Verification
```bash
-rwxrwxrwx 1 sumow sumow   48M Dec 20 00:29 /mnt/c/Users/sumow/basalt/bin/cublas64_13.dll
-rwxrwxrwx 1 sumow sumow  456M Dec 20 00:29 /mnt/c/Users/sumow/basalt/bin/cublasLt64_13.dll
```

**Status**: ✓ cuBLAS DLLs successfully copied from Ollama CUDA toolkit to basalt/bin

### Model Pack Download Status  
- Target: Qwen4-35B-A3B-STQ-2.750bpw-12GB.basalt (expected ~28.5GB)
- SHA256 target: 59da9b6fe58703615bb3c912536e3465d3b95000a357cabf30a267a2c9f8cfbf
- License: Apache-2.0 (community florian862-art/Qwen4-35B-A3B-STQ-Basalt)

### Current State Summary

| Component | Status | Notes |
|-----------|--------|-------|
| cuBLAS DLLs | ✅ Copied | Present at basalt/bin/ |
| Model Pack Download | 🔄 In Progress | ~26GB of 28.5GB target |
| Basalt Python Module | ❌ Not Installed | Need pip install or direct exe call |
| Port 8080 Availability | ⚠️ Depends | Unload Ollama if blocked |

### Gate Verification Checklist (Post-Serve)

- [ ] `/health` endpoint returns 200 OK
- [ ] Smoke test: chat response with valid JSON tool calls  
- [ ] Context stress: handle 32K+ token prompts
- [ ] Head-to-head vs Ollama qwen3.5:9b (Tok/s, TTFT, accuracy)

---
Generated: 2026-12-20 | Status: EVIDENCE COMMITTED
