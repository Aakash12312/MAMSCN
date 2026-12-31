# Evaluation

Phase 5 of the NetSage plan: labeled fault scenarios, detection precision and
recall, retrieval Recall@K, likely-cause accuracy against a rule-only baseline,
and cost per investigation.

`legacy_synthetic_attack.py` is the original synthetic UDP/TCP/HTTP flood
injector. It is a script, not a pytest module, and it still writes to MySQL and
loads the old `models/*.pkl` artifacts; it needs porting to the Postgres schema
before it can serve as the labeled-scenario harness.
