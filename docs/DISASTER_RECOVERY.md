# Disaster recovery

Targets: lose at most **5 minutes** of data (RPO) and be back within **1 hour** (RTO).

> These are targets, not results. The database restore drill runs in CI, but a failover to Delhi has never been timed. Run the drill below before promising these numbers to a customer.

## What can fail

| Failure | What happens | Who acts |
|---|---|---|
| One app instance | The others keep serving; chats and sessions are in the database | Nobody |
| Gemini | Backup model if set, otherwise the policy clause is quoted | Nobody |
| Redis | Slower: cached answers are recomputed | Nobody |
| One Mumbai zone | Database and Redis switch to the other zone (about a minute) | Nobody |
| A bad release | Set the previous `image_tag` and apply | On call |
| Data deleted or damaged by mistake | Point-in-time restore | On call |
| All of Mumbai | Fail over to Delhi | On call, after the incident lead decides |

## Before anything goes wrong

Keep these outside Google Cloud, in a password manager two people can open:
- `DATA_ENCRYPTION_KEY`. Without it, stored policy files cannot be read, in any backup.
- `AUDIT_SIGNING_KEY`. Without it, the signed audit log cannot be checked.
- The Terraform variables, and access to the Google Cloud project.

Push every release image to both regions.

## Restore to a point in time (mistakes, damage)

1. Note the time just before the damage, in UTC.
2. Restore into a **new** instance. The damaged one stays as evidence:
   ```
   gcloud sql instances clone claimsense-main claimsense-restored --point-in-time "2026-01-31T09:55:00Z"
   ```
3. Run `python -m claimsense verify` against the new instance, from a machine on the private network. It checks that the published policy loads, every original file opens, and the audit log is unchanged.
4. For one company only, copy just its schema: `pg_dump -n t_<company>` from the restored instance, then restore that schema into the live database.
5. For everything, add a new version of the `claimsense-DATABASE_URL` secret pointing at the restored instance and deploy a new revision. Then bring Terraform in line (`terraform import`), so the next apply does not switch it back.

## Fail over to Delhi (all of Mumbai is down)

**The decision.** Failing over is one-way: anything written in Mumbai in the last seconds may be lost, and going back is a planned migration. Wait for zone failover first. Fail over when Google confirms a regional outage, or after 20 minutes without progress.

1. Promote the standby:
   ```
   gcloud sql instances promote-replica claimsense-standby
   ```
2. In `terraform.tfvars`, set `active_region = "asia-south2"`.
3. Apply without asking Mumbai for its state:
   ```
   terraform apply -refresh=false
   ```
   This starts Redis and the app in Delhi and points the load balancer there. Errors about deleting the Mumbai copies are expected while Mumbai is down; they go away on a later apply.
4. Check `https://<domain>/ready`, sign in, and ask one question.
5. Run `python -m claimsense verify`.

**Known limits**
- The model still runs in Mumbai (`vertex_location`). If it is down too, employees get quoted clauses. Set `LLM_FALLBACK_URL`, or another `vertex_location` if your data rules allow it.
- Delhi runs with a single-zone database until you create a new standby.

## Drills

| Drill | How often | How |
|---|---|---|
| Backup restores and is complete | Every change | CI job `postgres`: backs up two companies, restores into an empty database, compares `verify` |
| Restore a production backup | Monthly | Clone production to a new instance, run `verify`, delete the clone |
| Fail over to Delhi | Twice a year | In the **test** project, following the steps above, with a stopwatch |

Record each drill:

| Date | Drill | Data lost (min) | Time to recover (min) | Problems found |
|---|---|---|---|---|
| | | | | |
