# Public documents, edition 2.0

This is a release candidate. Keep the existing deployment until the notice
period has elapsed and the operator has reviewed both languages. The revision
removes the choice of a particular governing law, court and controlling
language. It retains operator details, complaint routes, transfer disclosures,
withdrawal procedures and the separate reward rules. It does not change
payment eligibility, processing locations or the laws that apply.

## Before release

1. Preserve the previous templates and rendered editions with their effective
   dates in the private consent archive. The API hashes templates before
   substitution. Never commit operator records or filled documents.
2. Check identity, registration and tax details, contact channels, deadlines,
   processing grounds and actual transfer safeguards with the operator.
   Verify the existing notice requirements in sections 12 and 14 of the
   previous terms and privacy policy. Allow at least 30 days and retain proof
   of notification. Do not serve new terms under the previous effective date.
3. Stage all five document pairs and the version map together. Confirm the
   effective date in both languages and check for unfilled placeholders.
   Exercise renewed acceptance of the terms and data processing consent
   with a test account. Keep optional publication consent separate.
4. Verify the terms, privacy, rules and both consent pages on narrow and
   wide screens. Confirm that registration links point to the served edition.
   A content change does not authorize rewriting historical consent records.

## Private operator configuration

Keep the operator file in the existing private mount outside the repository.
The supported fields are `OPERATOR_NAME`, `REGISTRATION_NUMBER`, `TAX_ID`,
`ADDRESS`, `EMAIL` and `EFFECTIVE_DATE`. Map registration and tax values
to the generic field names in the private configuration before rollout.
Never put real values in fixtures, source files, screenshots or Git history.
Use only placeholders in the public templates. Do not release pages showing
fallback labels. Keep archived originals private for previous consent records.
Historical redactions are not authoritative copies of accepted terms.

The template test pins the complete reviewed set. When changing a document,
review the full diff in both languages for private information and local legal
claims, update the edition and only then refresh the test digest. Do not merge
branches based on the superseded history. Reapply reviewed changes on the new
base without importing the old ancestry.
