# Deterministic provenance verification with verbatim fallback

Tailored resumes risk hallucinating metrics, dates, or unsupported claims if left to unconstrained LLM rewriting or an LLM-as-judge. We decided to let the tailoring LLM select `bullet_id`s and lightly adapt phrasing while enforcing a deterministic `Provenance Checker` that verifies every `bullet_id` exists in `Master Profile`, all explicit `metrics` appear verbatim, and no unverified numbers appear—retrying once or falling back to canonical `Verified Bullet` text rather than shipping ungrounded claims.
