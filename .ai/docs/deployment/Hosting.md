# Environment deployment

The active branch mapping and gateway cutover procedure are maintained in [Hosting_v01](https://github.com/dnatechy/App_api.kallah.in/blob/Hosting_v01/.ai/docs/deployment/Hosting.md). Use the matching child checkout and dedicated venv for each environment. The existing private parent .env supplies individually scoped credentials.

| Checkout | Branch | Prefix | Direct API base | Release bucket |
| --- | --- | --- | --- | --- |
| dev | Dev_v01 | LD | https://api.kallah.in/dev | kallah-dev |
| tst | Test_v01 | LT | https://api.kallah.in/tst | kallah-tst |
| prd | prd_v01 | LP | https://api.kallah.in/prd | kallah |

From the selected child checkout, run `KALLAH_PYTHON=/absolute/child/venv/bin/python bash Scripts/hosting/deploy.sh --check`. This verifies pinned WSGI identity, selected MySQL schema and R2 connectivity. The standard deploy command pulls the matching branch, performs its preflight and restarts that mount. Existing TST/PRD operation confirmations apply.
