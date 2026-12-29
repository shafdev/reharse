# PostgreSQL for Rehearse with Docker

Run these commands in Bash on the machine that will host PostgreSQL. This guide creates a PostgreSQL 16 instance, a database named `rehearse`, and an app login named `rehearse_app`. If Podman already serves PostgreSQL on port 5432 on this machine, keep using that instance or choose a different Docker host port, such as 5433. Use the same port in `DATABASE_URL`.

## 1. Check Docker

```bash
docker --version
docker info --format '{{.ServerVersion}}'
```

If Docker is missing, install Docker Engine using the guide for your VM. [Ubuntu](https://docs.docker.com/engine/install/ubuntu/) · [Debian](https://docs.docker.com/engine/install/debian/)

If your VM requires sudo for Docker, prefix the Docker commands below with `sudo`. For `docker run` in step 2, use `sudo --preserve-env=POSTGRES_PASSWORD docker run` so Docker receives the password.

## 2. Start PostgreSQL

Choose a password for the built-in `postgres` administrator. Bash hides the input and passes the password to Docker through the environment. The named volume holds the database files. The port mapping binds PostgreSQL to the machine's loopback address. [Docker run reference](https://docs.docker.com/reference/cli/docker/container/run/) · [PostgreSQL image](https://hub.docker.com/_/postgres)

```bash
read -rsp "PostgreSQL admin password: " POSTGRES_PASSWORD
printf '\n'
export POSTGRES_PASSWORD

docker run -d --name rehearse-postgres \
  -p 127.0.0.1:5432:5432 \
  -v rehearse-postgres-data:/var/lib/postgresql/data \
  -e POSTGRES_PASSWORD \
  docker.io/library/postgres:16

unset POSTGRES_PASSWORD
```

If the Docker container already exists, run `docker start rehearse-postgres`. Check for `accepting connections` before continuing.

```bash
docker exec rehearse-postgres pg_isready -h 127.0.0.1 -U postgres
```

## 3. Create the app login and database

Open `psql` as the administrator.

```bash
docker exec -it rehearse-postgres psql -U postgres -d postgres
```

Run each of these lines at the `postgres=#` prompt. Choose a separate password for the app login when prompted.

```text
CREATE ROLE rehearse_app LOGIN;
\password rehearse_app
CREATE DATABASE rehearse OWNER rehearse_app;
\q
```

## 4. Load and verify the schema

From the cloned Rehearse repository, apply the schema as the app login. The `-d rehearse` and `-U rehearse_app` flags select the database and the table owner.

```bash
docker exec -i rehearse-postgres psql -X -v ON_ERROR_STOP=1 \
  -U rehearse_app -d rehearse < db/schema.sql

docker exec rehearse-postgres psql -X -U rehearse_app -d rehearse -c '\dt'
```

Check that `conversations` and `messages` both list `rehearse_app` as owner.

## 5. Connect the app

In Rehearse's `.env` on the same machine, set the database URL using the app login password. Percent-encode special characters in the password, such as `@` as `%40`.

```dotenv
DATABASE_URL=postgresql://rehearse_app:YOUR_APP_PASSWORD@127.0.0.1:5432/rehearse
```
