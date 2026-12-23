# Deploying the demo to Cloud Run

Two services from one image: the MCP server and the demo sign-in service. Both keep state in memory for now, so each runs as **one instance at most**. Approvals and sign-ins are lost when an instance stops. Milestone 3 moves this to Postgres.

You need a Google Cloud project with billing turned on, and the `gcloud` CLI signed in. Run everything in a Bash shell from the repo root.

```bash
export REGION=us-central1
gcloud config set project YOUR_PROJECT_ID
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com
NUMBER=$(gcloud projects describe "$(gcloud config get-value project)" --format='value(projectNumber)')
SERVER=https://countersign-$NUMBER.$REGION.run.app
IDP=https://countersign-idp-$NUMBER.$REGION.run.app
```

Create the settings and store the two secrets:

```bash
uv run python scripts/deploy_env.py "$SERVER" "$IDP"
gcloud secrets create countersign-secret --data-file=.deploy/secret.txt
gcloud secrets create countersign-idp-key --data-file=.deploy/signing-key.pem
```

Give each service its own identity, able to read only its own secret:

```bash
PROJECT=$(gcloud config get-value project)
for pair in countersign:countersign-secret countersign-idp:countersign-idp-key; do
  name=${pair%%:*}; secret=${pair##*:}
  gcloud iam service-accounts create "$name"
  gcloud secrets add-iam-policy-binding "$secret" --role=roles/secretmanager.secretAccessor \
    --member="serviceAccount:$name@$PROJECT.iam.gserviceaccount.com"
done
```

Build once and deploy both:

```bash
gcloud artifacts repositories create demo --repository-format=docker --location=$REGION
IMAGE=$REGION-docker.pkg.dev/$PROJECT/demo/countersign:$(git rev-parse --short HEAD)
gcloud builds submit --tag "$IMAGE"

gcloud run deploy countersign --image "$IMAGE" --region $REGION --allow-unauthenticated \
  --service-account "countersign@$PROJECT.iam.gserviceaccount.com" \
  --min 1 --max-instances 1 --memory 512Mi --cpu-boost --env-vars-file .deploy/server.yaml \
  --set-secrets COUNTERSIGN_SECRET=countersign-secret:1

gcloud run deploy countersign-idp --image "$IMAGE" --region $REGION --allow-unauthenticated \
  --service-account "countersign-idp@$PROJECT.iam.gserviceaccount.com" \
  --max-instances 1 --memory 512Mi --cpu-boost --env-vars-file .deploy/idp.yaml \
  --set-secrets DEMO_IDP_SIGNING_KEY=countersign-idp-key:1 \
  --command uvicorn --args=--factory,demo_idp.app:create_app,--host,0.0.0.0,--port,8080
```

`--allow-unauthenticated` only means Google lets requests through. The server still checks a token on every MCP call.

## Finish milestone 0

1. In Claude, add `$SERVER/mcp` as a custom connector and sign in as Dana.
2. Ask it to "execute proposal prop_demo_1" and approve in the browser.
3. Repeat in Claude Code.
4. Time the first request after the server has been quiet for an hour. It should answer well within the 1 to 2 seconds Claude allows for `server/discover`.

## Cost

One server instance is always running, because a cold start takes about 2.1 seconds on one CPU before any time Cloud Run adds. That is too slow for Claude, which would fall back to an older protocol where approval links are unreliable.

At the idle rate for `us-central1` in December 2026, 1 vCPU and 512 MiB cost about **$10 a month** before any free allowance. Time spent handling requests is billed at a higher rate, after the free allowance. Image storage and builds are billed separately. Check [current prices](https://cloud.google.com/run/pricing), and set a budget alert under Billing. An alert tells you about spending but does not stop it.

The sign-in service still shuts down when idle, since Claude allows 10 seconds for sign-in calls. When it does, it forgets refresh tokens, so people have to sign in again once their one-hour access token runs out.

Google can restart a warm instance at any time, which clears pending approvals until milestone 3.

To stop paying for the warm instance:

```bash
gcloud run services update countersign --region $REGION --min 0
```
