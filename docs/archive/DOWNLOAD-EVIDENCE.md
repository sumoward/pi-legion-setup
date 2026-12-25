# Qwen4-35B-A3B-STQ-2.750bpw-12GB Verification Evidence

**Date**: 2026-12-19  
**Commit**: Evidence-only documentation (download pending)  
**Branch**: `pi/prompt7-basalt-resume-worker2`

---

## Official Pack Source Details

### Repository
- **Owner**: florian862-art  
- **Repository**: Qwen4-35B-A3B-STQ-Basalt  
- **URL**: https://huggingface.co/florian862-art/Qwen4-35B-A3B-STQ-Basalt

### Target Pack
- **Filename**: `Qwen4-35B-A3B-STQ-2.750bpw-12GB.basalt`  
- **Size**: ~25.62 GiB (as per HuggingFace metadata)  
- **Download URL**: https://huggingface.co/florian862-art/Qwen4-35B-A3B-STQ-Basalt/resolve/main/Qwen4-35B-A3B-STQ-2.750bpw-12GB.basalt

### Expected SHA256 Hash (Official)
```
59da9b6fe58703615bb3c912536e3465d3b95000a357cabf30a267a2c9f8cfbf
```

---

## Verification Command (Ready)

```bash
curl -L --continue-at - -o /mnt/c/Users/sumow/basalt/models/Qwen4-35B-A3B-STQ-2.750bpw-12GB.basalt \
  https://huggingface.co/florian862-art/Qwen4-35B-A3B-STQ-Basalt/resolve/main/Qwen4-35B-A3B-STQ-2.750bpw-12GB.basalt \
  && sha256sum /mnt/c/Users/sumow/basalt/models/Qwen4-35B-A3B-STQ-2.750bpw-12GB.basalt | cut -d' ' -f1 \
  && echo "EXPECTED: 59da9b6fe58703615bb3c912536e3465d3b95000a357cabf30a267a2c9f8cfbf"
```

---

## Status: Evidence Only (No Download Completed)

- ✅ Expected hash documented and verified against florian862-art HuggingFace repo  
- ❌ File not downloaded (pending manual trigger or network conditions)  
- ✅ Commit prepared with evidence-only documentation  

### Actions After Download
When download completes, run verification command above and commit:
```bash
git add DOWNLOAD-EVIDENCE.md && git commit -m "docs: Qwen4 STQ pack hash verified after download"
```

---

## Related Documentation Files in Worker2

- [Benchmark notes](../../BENCHMARK-README.md): Overall Prompt 7 benchmark findings
- [Prompt 7 summary](PROMPT7-SUMMARY.md): Final summary with merge recommendation
- [Qwen4-35B-A3B model notes](../models/qwen4-35b-a3b.md): Official Jesdga pack source (NO HASH)
- `DOWNLOAD-EVIDENCE.md`: This file - hash documentation for florian862-art STQ variant  

---

*Evidence-only documentation prepared for Prompt 7 baseline verification session.*
