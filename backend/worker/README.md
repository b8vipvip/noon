# Noon Ops Worker

The worker is a separate systemd process and uses its own WORKER_TOKEN. It polls only the local API, claims only approved tasks, renews leases, and runs an allowlist of local deterministic handlers.

## Supported handlers
- `system_check`: returns a basic worker task check result.
- `pricing_analysis`: computes an indicative SAR unit margin from explicit inputs. VAT and platform-fee assumptions are included in the result; this is not a tax calculation.
- `product_draft`: validates and formats a product draft only; it never publishes.
- `inventory_check`: calculates available stock and reorder warning.
- `research`: summarizes supplied evidence only; it does not claim market research or sales ranking.

Unknown task types fail closed. No arbitrary shell, URL fetch, Noon seller mutation, or purchase action exists in the worker.

## Server install
- Copy `deploy/noon-ops-worker.service` to `/etc/systemd/system/`.
- Create root-owned mode-0600 `/etc/noon-ops/worker.env`.
- Add the same independent WORKER_TOKEN to `/etc/noon-ops/service.env` for the API, not the ADMIN_TOKEN.
- Enable the service only after both sides contain the same token.
