# PolygonMigration – Documentation

## 1. Overview

PolygonMigration is a Django web app that copies programming problems from [Polygon](https://polygon.codeforces.com) into our own system. Staff users enter a Polygon problem ID, review the fetched problem, choose a difficulty and tags, and then run three separate migrations: problem to the database, test-case previews to the database, and full test-case files to cloud storage.

All screens live on one page (`/`, view `problems.views.index`). Every button on that page POSTs to the same URL; the hidden field that is present (`migrate_to_db`, `migrate_test_cases_to_db`, `migrate_to_azure`) decides which flow runs.

## 2. Architecture

| Component | Role |
|-----------|------|
| Django (`problems`, `users`, `contents`) | UI, login, migration logic |
| PostgreSQL | Problems, tags, sample and regular test-case rows, users, sessions |
| Redis | 30-minute cache of fetched test cases, so repeated clicks do not re-download them from Polygon |
| Polygon API | Source of problem metadata, statement package, test cases, checker, main solution |
| Cloud storage (Azure Blob or S3) | Full test-case input/output files and the custom checker, read by the judge |

Code map:

| File | Responsibility |
|------|----------------|
| `problems/views.py` | `index` view (all flows) and `parse_problem_html` |
| `problems/polygon_api.py` | Polygon request signing, API calls, package download, checker compile/upload, Redis helpers |
| `problems/storage.py` | `BaseStorage`, `AzureStorage`, `get_storage()` / `get_storage_label()` |
| `problems/S3Testcase.py` | `S3Storage` (also works with S3-compatible endpoints) |
| `problems/AzureTestcase.py` | `AzureBlobManager` used by `AzureStorage` |
| `users/views.py`, `users/backends.py` | Email login, staff check |

## 3. Flows

Flows 2–5 are all handled by `index`. Flow 2 (fetch) also runs at the start of flows 3–5, because the page is re-rendered with fresh data after each action.

### Flow 1 – Login

**What the user clicks:** Opens `/users/login/` (any protected page redirects there), types email and password, clicks the login button.

**Data sent:** `POST /users/login/` with `email`, `password`, `csrfmiddlewaretoken`.

**Backend, in order:**
1. `login_view` logs out any already-signed-in user.
2. Calls `authenticate(request, username=email, email=email, password=password)`.
3. `users.backends.EmailBackend` loads the user by `email`, checks the password and `is_active`.
4. If the user is found, `login_view` checks `user.is_staff`. If true it calls `login()` and redirects to `problems:index` (`/`).
5. Otherwise it adds an error message and re-renders the login page.

**Polygon APIs called:** none.

**Read / written:** reads `users_user`; writes a row in `django_session` (cookie lifetime 1 day, `SESSION_COOKIE_AGE`).

**What the user sees:**
- Success: the migration page with the "Enter Polygon Problem ID" form.
- Wrong email or password: `Invalid email or password.`
- Valid user without staff flag: `You do not have staff access.`
- Logout button (`POST /users/logout/`) ends the session and returns to the login page.

### Flow 2 – Fetch a problem from Polygon

**What the user clicks:** Types a Polygon problem ID and clicks **Fetch Problem**. A full-page overlay shows "Fetching test cases...".

**Data sent:** `POST /` with `problem_id`, `csrfmiddlewaretoken`. No action flag is set.

**Backend, in order:**
1. `index` is guarded by `user_passes_test(is_authenticated and is_staff)`; others are redirected to `/users/login/`.
2. Looks up `Problem` by `polygon_id`. If it exists, it pre-fills difficulty and tags from the database and fetches the main solution (see APIs below).
3. Opens `transaction.atomic()`.
4. Fetches problem info (`problem.info`).
5. Downloads the latest `standard` package, extracts it in a temp directory, reads `problem.html` and deletes the temp directory. `parse_problem_html` extracts title, legend (statement), input spec, output spec and notes.
6. Fetches all test cases and writes them to Redis with a 30-minute expiry.
7. Reads the checker name. Names starting with `std::` are mapped to a standard checker (`ncmp`, `fcmp`, …); anything else becomes `custom`.
8. Counts tests, builds the `fetched_problem` context (slug is `slugify(title)`) and renders `problems/index.html`.

**Polygon APIs called** (all `POST https://polygon.codeforces.com/api/<method>`, signed with `apiKey`, `time`, `apiSig`):

| Method | Purpose | Called from |
|--------|---------|-------------|
| `problem.info` | name, time limit, memory limit | `get_problem_info` |
| `problem.packages` | list packages, pick latest `standard` | `download_and_extract_package` |
| `problem.package` | download the ZIP containing `problem.html` | `download_and_extract_package` |
| `problem.tests` | list tests (index, `useInStatements`, description) | `get_all_test_cases`, `get_test_cases` |
| `problem.testInput` | input of one test | `get_all_test_cases` |
| `problem.testAnswer` | expected output of one test | `get_all_test_cases` |
| `problem.checker` | checker name | `index`, `get_custom_checker_info` |
| `problem.updateWorkingCopy`, `problem.solutions`, `problem.viewSolution` | main solution (only when the problem is already in our DB) | `index` |

**Read / written:**
- Reads `problems_problem` and its tags.
- Writes Redis keys `polygon_migration_test_cases_<polygon_id>_count` and `..._test_<n>` (expire after 30 min).
- Writes nothing to PostgreSQL.

**What the user sees:** A "Fetched Problem" section with the title, slug, time and memory limit, checker type (plus custom checker name if any), test-case count, a table of test cases with 50-character previews and **View Full** buttons, the main solution with a **Copy** button, a difficulty dropdown and a tag picker. If the problem is already in the database, its Database Problem ID and Algopath link are shown; otherwise `Please migrate to database first.` appears. Failures show `Migration failed and all changes have been rolled back. Reason: <error>`.

### Flow 3 – Create or update the problem in the database

**What the user clicks:** Chooses a difficulty, picks or types tags, clicks **Create/Update problem in Database**.

**Data sent:** `POST /` with `problem_id`, `migrate_to_db=1`, `difficulty` (`easy`/`medium`/`hard`), one `tags` field per selected tag, `csrfmiddlewaretoken`.

**Backend, in order:**
1. Runs the fetch steps from Flow 2 (data comes from Polygon again; test cases come from Redis if cached).
2. If `difficulty` is empty it raises an error and the transaction rolls back.
3. Finds `Problem` by `polygon_id`. If found it overwrites title, slug, difficulty, statement, input/output format, limits, checker type, test-case count and notes; otherwise it creates a new row.
4. Clears the problem's tags and re-adds each selected tag with `get_or_create` on `ProblemTag.tag_name`.
5. Takes the tests flagged `is_sample`, strips trailing whitespace, skips tests with empty input or output, and updates/creates `SampleTestCase` rows with order 1, 2, …
6. Re-reads the problem and fetches the main solution for display.

**Polygon APIs called:** same as Flow 2 (test cases are served from Redis when cached, so `problem.testInput` / `problem.testAnswer` are usually skipped).

**Read / written:**
- Writes `problems_problem`, `problems_problemtag`, `problems_problem_extra_tags`, `problems_sampletestcase`.
- Reads Redis for test cases.
- Everything is inside one `transaction.atomic()` block.

**What the user sees:** A blue alert: `Problem '<title>' created in database successfully.` or `... updated in database successfully.`, with ` Custom checker '<name>' detected.` appended when relevant. The Database Problem ID and Algopath link now appear, and the two other migrate buttons become enabled. Missing difficulty shows `Migration failed and all changes have been rolled back. Reason: Please select a difficulty level before migrating to database.`

### Flow 4 – Migrate test-case descriptions to the database

**What the user clicks:** **Migrate Test Description to Database** (disabled until the problem exists in the database).

**Data sent:** `POST /` with `problem_id`, `migrate_test_cases_to_db=1`, `csrfmiddlewaretoken`.

**Backend, in order:**
1. Runs the fetch steps from Flow 2.
2. Loads the `Problem` by `polygon_id`; if missing, raises `Please migrate the problem to the database first.`
3. Gets test cases from Redis, falling back to Polygon (and re-caching).
4. For each test with non-empty input and output: strips trailing whitespace, truncates input and output to the first 260 characters, and updates the existing `ProblemTestCase` at the same position or creates a new one with `is_sample`, `description` and `order`.

**Polygon APIs called:** same as Flow 2; `problem.testInput` / `problem.testAnswer` only if Redis has expired.

**Read / written:**
- Reads Redis and `problems_problem`.
- Writes `problems_problemtestcase`.
- Full files are not written here; see Flow 5.

**What the user sees:** A green alert `Test cases description migrated to database Successfully.` If the problem is not yet in the database: `Migration failed and all changes have been rolled back. Reason: Please migrate the problem to the database first.`

### Flow 5 – Migrate test cases to cloud storage

**What the user clicks:** **Migrate Test Cases to Azure Blob Storage** or **… to Amazon S3** (label comes from `STORAGE_PROVIDER`; disabled until the problem exists in the database).

**Data sent:** `POST /` with `problem_id`, `migrate_to_azure=1` (field name is historical and used for both providers), `csrfmiddlewaretoken`.

**Backend, in order:**
1. Loads the `Problem` by `polygon_id`. If missing it returns immediately with `Problem with Polygon ID <id> has not been migrated to the database yet. Please migrate the problem to the database first before migrating test cases to Azure.`
2. Deletes Redis keys `oj_dev_with_redis_storage_test_cases_<db_id>*` (the judge-side cache for this problem).
3. Calls `get_custom_checker_info` to detect a custom checker.
4. `migrate_to_storage`:
   1. Reads test cases from Redis, falling back to Polygon.
   2. `get_storage()` builds the Azure or S3 backend from settings.
   3. `empty_blob(db_id)` deletes everything under `test_cases/<db_id>/`.
   4. Uploads `test_cases/<db_id>/NN` (input) and `NN.a` (output) for every test that has both; others are skipped with a warning.
   5. `upload_custom_checker`: fetches the checker source, compiles it with `g++ -std=gnu++17 -O2`, and uploads `custom_checker` (`.exe` on Windows). If compilation fails, uploads `custom_checker.cpp` instead.
5. Runs the Flow 2 display steps, then re-renders the page.
6. On any exception, the database transaction rolls back and the Redis test-case cache for the problem is cleared.

**Polygon APIs called:** `problem.checker`; `problem.tests`, `problem.testInput`, `problem.testAnswer` (only when Redis is empty); `problem.viewFile` with `type=source`, then `type=resource`, then `<name>.cpp` as fallbacks for the checker source; plus the Flow 2 calls.

**Read / written:**
- Reads `problems_problem` (for the database id) and Redis.
- Writes cloud storage under `test_cases/<db_id>/`.
- Deletes Redis keys `oj_dev_with_redis_storage_test_cases_<db_id>*`.
- Writes no database rows.

**What the user sees:** A green alert `Test cases migrated to <Azure Blob Storage | Amazon S3> successfully.`, with ` Custom checker '<name>' was also compiled and uploaded.` when applicable. A failure shows `Azure migration failed: <error>` or `Migration failed and all changes have been rolled back. Reason: <error>`.

## 4. Polygon API reference

- **Base URL:** `https://polygon.codeforces.com/api/<method>`, HTTP `POST`.
- **Signing:** each request adds `apiKey` and `time` (Unix seconds). The signature is `apiSig = <6 random chars> + sha512("<rand>/<method>?<sorted params>#<API_SECRET>")`. The secret itself is never sent.
- **Responses:** JSON `{status, result}`; `status: FAILED` raises `Polygon API Error: <comment>`. `problem.testInput`, `problem.testAnswer`, `problem.viewFile` and `problem.viewSolution` return plain text, and `problem.package` returns a ZIP.
- **Prerequisite:** the problem needs a built `standard` package on Polygon, otherwise the fetch fails with `No standard package found for this problem`.
- **Parsing:** `problem.html` is read with `lxml`, using the classes `title`, `legend`, `input-specification`, `output-specification` and `note`.

Endpoints used: `problem.info`, `problem.packages`, `problem.package`, `problem.tests`, `problem.testInput`, `problem.testAnswer`, `problem.checker`, `problem.viewFile`, `problem.updateWorkingCopy`, `problem.solutions`, `problem.viewSolution`.

## 5. Storage layer

`get_storage()` (`problems/storage.py`) returns the backend chosen by `STORAGE_PROVIDER`. Both backends implement `upload_blob`, `empty_blob` and `upload_test_case` from `BaseStorage`. An unknown provider or missing credentials raises `ImproperlyConfigured`.

Object layout (same for both providers):

```text
test_cases/
  <db_problem_id>/
    01            test 1 input
    01.a          test 1 expected output
    02
    02.a
    custom_checker | custom_checker.exe | custom_checker.cpp
```

To add a provider: subclass `BaseStorage`, implement the three methods, register it in `get_storage()`, and add its settings to `settings.py` and `.env.example`.

## 6. Data model (`problems/models.py`)

| Model | Key fields |
|-------|-----------|
| `Problem` | `polygon_id` (unique), `title`, `slug` (unique), `difficulty`, statement, input/output format, `time_limit`, `memory_limit`, `checker_type`, `test_case_count`, `notes`, `extra_tags` |
| `ProblemTag` | `tag_name` (unique) |
| `SampleTestCase` | `problem`, `input`, `output`, `order` |
| `ProblemTestCase` | `problem`, `is_sample`, `input`, `output`, `description`, `order` |

## 7. Configuration reference

Variables are read from `PolygonMigration/.env` at startup (restart the server after changing them). `.env.example` is the template.

| Variable | Required | Purpose |
|----------|----------|---------|
| `SECRET_KEY` | Yes | Django secret key |
| `DEBUG` | No (default `False`) | `True` enables debug mode |
| `ALLOWED_HOSTS` | Yes in production | Comma-separated host names |
| `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT` | Yes | PostgreSQL connection |
| `REDIS_HOST`, `REDIS_PORT` | Yes | Redis connection |
| `REDIS_PASSWORD` | If Redis has a password | Redis auth |
| `REDIS_SSL` | No (default `False`) | `True` for TLS Redis, e.g. Azure Redis |
| `POLYGON_API_KEY`, `POLYGON_API_SECRET` | Yes (app refuses to start without them) | Polygon API credentials |
| `STORAGE_PROVIDER` | No (default `azure`) | `azure` or `s3` |
| `AZURE_STORAGE_ACCOUNT_URL`, `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_USERNAME`, `AZURE_PASSWORD`, `AZURE_CONTAINER_NAME` | When `STORAGE_PROVIDER=azure` | Azure Blob Storage login and container |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_REGION`, `AWS_S3_BUCKET_NAME` | When `STORAGE_PROVIDER=s3` | S3 credentials and bucket |
| `AWS_S3_ENDPOINT_URL` | No | Custom endpoint for S3-compatible services (Backblaze B2, R2, MinIO) |
| `CUSTOM_CHECKER_DIR` | No | Directory used to compile the custom checker; a temp directory is used if unset |

## 8. Running locally

```powershell
python -m venv venv
venv\Scripts\activate
pip install -r requirement.txt
copy .env.example .env        # then fill in the values
python manage.py migrate
python manage.py createsuperuser   # the user must have is_staff=True
python manage.py runserver         # open http://localhost:8000/
```
