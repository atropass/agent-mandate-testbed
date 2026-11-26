# Paper (Elsevier `elsarticle`)

- `main.tex` + `sections/*.tex`: the paper (preprint, 12pt, single column), 16 pages including references.
- `highlights.tex`: the five highlights (each at most 85 characters), as the separate file Elsevier asks for.
- `figures/drawio/`: conceptual figures. A missing file shows a placeholder box, so the paper always compiles.
- `supplement/`: Supplementary Material, a separate document with sections S1–S9 that the main text cites by number (`\supp{N}`):
  S1 standards, S2 testbed details, S3 prompts, S4 attack library and all 72 payloads, S5 experimental design and run counts,
  S6 full results and threats to validity, S7 additional result tables, S8 robustness analyses and cost scenarios, S9 reproducibility.
  Its data figures are in `supplement/figures/`.
- Numbers: every number is taken from the aggregated results in `../results/tables/` and `../results/processed/`.
  Aggregated results are included; raw run records are available on request.
- Build: `tectonic -X compile main.tex` (or pdfLaTeX + BibTeX); likewise `supplement/supplement.tex` and `highlights.tex`.
- Open items for the authors are marked in red as `[TODO: ...]`.
