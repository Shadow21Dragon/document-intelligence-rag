# Report template

Copy this skeleton to `report.json`, fill it from `search`/`compare`
output, then render with:

```
python scripts/docint.py report --input report.json --format md --out report.md
```

Rules: factual findings need ≥1 verbatim citation; `conflicting`
needs ≥2; unsupported parts go to `gaps`, never into findings.

```json
{
  "title": "Payment terms comparison",
  "question": "How do payment terms differ between contract A and contract B?",
  "findings": [
    {
      "id": "F1",
      "statement": "Contract A allows 45 days for payment.",
      "status": "supported",
      "citations": [
        {"doc": "<16-hex-id-or-exact-filename>", "page": 1,
         "quote": "Payment terms are net 45 days from invoice date."}
      ]
    },
    {
      "id": "F2",
      "statement": "The contracts differ on payment term length.",
      "status": "conflicting",
      "citations": [
        {"doc": "<id-A>", "page": 1, "quote": "Payment terms are net 45 days from invoice date."},
        {"doc": "<id-B>", "page": 1, "quote": "Payment terms are net 30 days from invoice date."}
      ]
    },
    {
      "id": "F3",
      "statement": "A governing-law clause is specified.",
      "status": "not_found",
      "citations": []
    }
  ],
  "conflicts": [
    {
      "topic": "Payment term (days)",
      "positions": [
        {"doc": "<id-A>", "page": 1, "quote": "Payment terms are net 45 days from invoice date.",
         "claim": "Contract A: 45 days."},
        {"doc": "<id-B>", "page": 1, "quote": "Payment terms are net 30 days from invoice date.",
         "claim": "Contract B: 30 days."}
      ]
    }
  ],
  "gaps": ["No governing-law clause was found in either contract."]
}
```
