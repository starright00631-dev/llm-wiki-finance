"""Cross-broker comparison module.

Extracts structured data from multiple broker reports on the same ticker and
produces decision-grade comparison artifacts that a senior financial analyst
would actually use (not a chatbot Q&A).

Artifacts produced:
  1. Thesis Pillar Gap Matrix — surfaces blind spots (what each broker missed)
  2. Assumption Decomposition Matrix — where exactly do brokers disagree numerically?
  3. TP Trajectory & Drift Monitor — direction matters more than level
  4. Catalyst Falsification Calendar — when does the thesis die?
  5. Risk Factor Coverage Gap — what's NOT said
  6. Methodology Comparison — are TPs even comparable?

Anti-hallucination: every numeric value must carry a verbatim_quote that is
byte-found in the source PDF text. Non-grounded values are dropped before
comparison (G7-equivalent filter).
"""
