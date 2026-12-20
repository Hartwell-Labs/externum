# LinkedIn — Externum 4.4.0 "Titan" (EN)

Paste the text below as the post body; attach `externum-linkedin.pdf` as a
document (LinkedIn renders it as a scrollable 7-page document).

---

Externum 4.4.0 "Titan" is out: the bytecode VM now does everything that only the Python transpiler could — comprehensions, inheritance with `super()`, generators, `with` blocks, enums as values, star unpacking, `defer`, f-strings with format specs — and with the operand-order and receiver bugs fixed in both backends, `examples/pokedex.ext` prints byte-identical output on `--backend vm` and `--backend python`. 33 new regression tests, 452 total.

---

## Shorter variant

Externum 4.4 "Titan": the bytecode VM caught up with the Python backend — same source, same output, byte for byte. 33 new tests, 452 total.

## What is in the document

7 pages, English, covering the whole gap between 0.1.0 and 4.4.0:

1. **Cover** — Titan, the parity claim, diff: 0 bytes on `pokedex.ext`
2. **The gap** — 0.1.0 → 4.4.0, release by release, with test counts (366 → 452)
3. **Backend parity** — what the VM can finally do, plus the real `diff` proof
4. **The defect list** — 12 before/after rows, and the rest of the fixes
5. **The receipts** — issues #19–#22, the 33-test guard, verification ledger
6. **Targets and numbers** — python / bash / exbc, benchmarks, the generated bash
7. **The language** — surface, tooling, 6.4 KB bootstrap, project layout

Every number in it comes from the repository or from a command run on this
machine (452 tests OK, 33 tests OK, `hello.py` 161 B, `hello.exbc` 334 B, empty diff).

## Files

- `externum-linkedin.pdf` — the attachment (A4, 7 pages, English)
- `linkedin.html` — source; edit and rebuild:

```bash
chromium --headless --disable-gpu --no-sandbox --no-pdf-header-footer \
  --print-to-pdf=externum-linkedin.pdf linkedin.html
```

Each `.page` section is one A4 page. The footer carries the page number
(`0N / 07`) — update it if pages are added or removed.
