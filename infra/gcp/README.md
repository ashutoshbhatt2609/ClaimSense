# ClaimSense in India on Google Cloud

Mumbai (`asia-south1`) runs everything. Delhi (`asia-south2`) keeps a live copy of the database, database backups, and a second copy of the files.

> **Status: written, not yet applied.** CI checks the syntax and types (`terraform validate`). No one has created these resources yet, so expect to fix small things on the first `apply`, and do it in a test project.

**It costs money from the first apply.** The main items are a two-zone database, a standby database, a two-node Redis and at least two always-on app instances. Price it in the Google Cloud calculator first. For a demo, use the free setup in [docs/DEPLOY.md](../../docs/DEPLOY.md) instead.

## Set up

You need a Google Cloud project with billing, Terraform 1.6+, `gcloud`, Docker, and a domain.

1. Create a private bucket for Terraform's state. The state contains the database password.
2. Create `terraform.tfvars` (it is ignored by git):
   ```
   project     = "my-project"
   domains     = ["claims.example.com"]
   admin_email = "hr@example.com"
   alert_email = "oncall@example.com"
   ```
3. Create everything except the app:
   ```
   terraform init -backend-config="bucket=<state bucket>"
   terraform apply
   ```
4. Add the four secret values yourself, for example:
   ```
   python -c "import secrets,base64; print(base64.b64encode(secrets.token_bytes(32)).decode(), end='')" | gcloud secrets versions add claimsense-DATA_ENCRYPTION_KEY --data-file=-
   ```
   Do the same for `AUDIT_SIGNING_KEY` and `METRICS_TOKEN`, and set your own `ADMIN_PASSWORD`. **Keep a copy of `DATA_ENCRYPTION_KEY` in a password manager: without it the stored policy files can never be read.**
5. Build `addons/deploy/Dockerfile.production`, then push it to both addresses in `terraform output image`.
6. Set `image_tag` in `terraform.tfvars` and apply again.
7. Point each domain at `terraform output load_balancer_ip`. The certificate takes up to an hour.

**Before real employees use it**
- Check that your Gemini models are offered in `asia-south1` on Vertex AI's locations page, and that the request is *processed* there, not only stored.
- Ask Google for zero data retention if you need it. Vertex AI can cache and log prompts for abuse monitoring by default.

## What stays in India, and what may not

| Data | Where |
|---|---|
| Accounts, chats, policies, backups, files | Mumbai and Delhi |
| Questions sent to Gemini (personal details already masked) | Mumbai, if the model is offered there |
| HTTPS connections | Decrypted at the Google edge location nearest the user. For a strict in-India rule, replace the global load balancer with a regional one |

## Updates

Push a new tag to both registries, change `image_tag`, and apply. Cloud Run starts the new version and moves traffic only once `/ready` passes. To go back, set the previous tag.

For failover to Delhi, see [docs/DISASTER_RECOVERY.md](../../docs/DISASTER_RECOVERY.md).
