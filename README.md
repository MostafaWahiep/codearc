# CodeArc

CodeArc is an interactive software engineering challenge platform.

Run the commands below from the repository root unless stated otherwise.

## Repository structure

- `extension/` — VS Code extension
- `backend/` — Flask API and progression services
- `challenges/` — versioned challenge definitions, tests, and starter projects
- `shared/` — shared schemas and TypeScript contracts

## Backend

Create the virtual environment and install dependencies:

```sh
python3 -m venv backend/.venv
backend/.venv/bin/python -m pip install -r backend/requirements.txt
```

Run the development server:

```sh
PYTHONPATH=backend backend/.venv/bin/python -m flask --app app run --debug
```

Run all backend tests:

```sh
PYTHONPATH=backend backend/.venv/bin/python -m unittest discover -s backend/tests
```

Validate every challenge manifest against the shared JSON Schema and check its public assets:

```sh
npm run validate:challenges
```

Each level's `testsPath` points to public tests. An optional `privateTestsPath`
points to a backend-only directory relative to the same challenge release,
such as `level-1/private-tests`. Provision these Git-ignored directories before
starting the backend, and restart it after changing the release layout. The
backend checks for overlaps when it loads each release and checks for the
directory when it loads the suite for grading.

The backend grader fixture can launch Python subjects from stored snapshots
using a local Docker daemon. Prepare the Python image and run the opt-in
integration checks with:

```sh
docker pull python:3.14-slim
CODEARC_TEST_DOCKER=1 PYTHONPATH=backend backend/.venv/bin/python \
  -m unittest discover -s backend/tests -p test_docker_subject_launcher.py
```

Inside a Flask app context, call
`app.container.submission_grader().grade(submission_id)` with a saved submission
UUID to run its current and regression suites. The service returns a structured
result for the caller to use when recording progression. Each grade gets a fresh
pytest subprocess with a 30-second execution deadline. The supervisor reclaims
containers labeled for that job and removes its temporary workspace.

Python linting and static type checking are not configured yet. Add the chosen tools to the backend dependencies before adding commands for them here.

## VS Code extension

Install the npm workspace dependencies from the repository root:

```sh
npm install
```

Run the extension tests:

```sh
npm --prefix extension test
```

Run linting:

```sh
npm --prefix extension run lint
```

Run TypeScript type checking:

```sh
npm --prefix extension run check-types
```

Build the extension, including linting and type checking:

```sh
npm --prefix extension run compile
```

Open `extension/` in VS Code and press `F5` to launch the Extension Development Host.
