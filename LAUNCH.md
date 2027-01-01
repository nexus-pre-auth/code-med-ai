# Launch checklist — Flask app (`codemedgroup/`)

The Next.js app is parked: its Supabase tables are not defined anywhere in this repo.

## Before deploying
1. Make this GitHub repo private.
2. In Railway, set the root directory to `codemedgroup`.
3. Add a volume mounted at `/data` and set `DB_PATH=/data/nexusauth.db`. Without it, accounts, API keys and leads are lost on every deploy.
4. Set the variables:

| Variable | Value |
|---|---|
| `SECRET_KEY` | Long random value. Keep it the same between deploys |
| `ANTHROPIC_API_KEY` | From the Claude Console. Set a monthly spend limit there too |
| `ADMIN_PASSWORD` | Long random value. Opens `/admin/leads` (any username) |
| `AI_DAILY_LIMIT_PER_USER` | Default 50 |
| `AI_DAILY_LIMIT_TOTAL` | Default 500 across all users and API keys |

Do not set `REQUIRE_AUTH=false` in production.

## Test the deployed site (no patient data)
- [ ] `/api/v1/status` shows `"valid": 8019`.
- [ ] `/chat` sends a signed-out visitor to login.
- [ ] Sign up, then ask: "Does E11.9 map to a V28 payment HCC?" Expect HCC 38.
- [ ] Generate one appeal letter and check every citation in it.
- [ ] RAF simulator: age 72, female, `E11.22 I50.22 J44.9 N18.32` gives a raw score of 1.733.
- [ ] Send the contact form, then find the message at `/admin/leads`.
- [ ] Redeploy, then confirm your account and the lead are still there.

## Before taking money or patient data
- [ ] A certified coder has spot-checked the V28 data.
- [ ] LCD text marked `[UNVERIFIED]` is checked against cms.gov or removed.
- [ ] Every plan feature on the pricing section is something you can deliver today.
- [ ] No BAA is offered until a lawyer has reviewed it and your vendors have signed theirs.

## Known gaps
- No password reset or email verification.
- No lead notifications: check `/admin/leads` daily.
- Identifier blocking catches SSNs and Medicare numbers only, not names or birth dates.
- Paid plans are not self-service: change `tier` in the `api_keys` table by hand.
- PACE scores cover the V28 half only. RAF covers community, non-dual members aged 65+.

## Tests
`pip install -r requirements.txt pytest hccinfhir==0.6.0 && pytest tests` from `codemedgroup/`.
