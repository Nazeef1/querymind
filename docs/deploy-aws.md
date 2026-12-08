# Deploying QueryMind on AWS

This setup uses **Amazon RDS for PostgreSQL** for the database and **AWS App Runner** for the API container. GitHub Actions pushes images to **Amazon ECR**.

## 1. Database (RDS)

1. Create an RDS PostgreSQL 16 instance (for a demo, `db.t4g.micro` is enough). Put it in a VPC that App Runner can reach through a VPC connector.
2. Connect as the master user. Create the database, the read-only role and the sample data:

   ```bash
   psql "host=<rds-endpoint> user=<master> dbname=postgres" -c "CREATE DATABASE querymind"
   psql "host=<rds-endpoint> user=<master> dbname=querymind" -f docker/initdb/01-reader-role.sql
   querymind seed --database-url "postgresql+psycopg://<master>:<password>@<rds-endpoint>:5432/querymind"
   ```

   Change the `querymind_reader` password in production: `ALTER ROLE querymind_reader PASSWORD '...'`.

## 2. Container registry (ECR)

```bash
aws ecr create-repository --repository-name querymind
```

## 3. GitHub OIDC role

Create an IAM role that GitHub Actions can assume through OIDC. Its trust policy should cover `token.actions.githubusercontent.com` with `repo:<owner>/querymind:*`. Its permissions should allow ECR push (`ecr:GetAuthorizationToken`, `ecr:BatchCheckLayerAvailability`, `ecr:InitiateLayerUpload`, `ecr:UploadLayerPart`, `ecr:CompleteLayerUpload`, `ecr:PutImage`) and `apprunner:StartDeployment`.

## 4. App Runner service

Create the service from the ECR image (`querymind:latest`) with:

- port `8000`, health check path `/health`
- environment variables:
  - `QUERYMIND_DATABASE_URL=postgresql+psycopg://querymind_reader:<password>@<rds-endpoint>:5432/querymind`
  - `GROQ_API_KEY` (store it in AWS Secrets Manager and reference it from App Runner)
  - `QUERYMIND_REFERENCE_DATE=2025-12-31` (only for the static sample data)
- a VPC connector to the RDS subnets
- automatic deployments **off** (the workflow triggers deployments)

1 vCPU / 2 GB is enough. The embedding model is baked into the image, so it is not downloaded at startup.

## 5. Repository secrets

Add these in GitHub under *Settings, Secrets and variables, Actions*:

| secret | example |
|---|---|
| `AWS_ROLE_ARN` | `arn:aws:iam::123456789012:role/querymind-deploy` |
| `AWS_REGION` | `us-east-1` |
| `ECR_REPOSITORY` | `querymind` |
| `APP_RUNNER_SERVICE_ARN` | `arn:aws:apprunner:us-east-1:...:service/querymind/...` |
| `GROQ_API_KEY` | used by the regression-eval workflow |

Then run **Actions, Deploy to AWS, Run workflow**.
