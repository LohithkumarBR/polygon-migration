# Issues Analysis

**How I tested.** I ran the app's `index` view through Django's test client with a staff user, using an in-memory SQLite database. The Polygon API, Redis and cloud storage were replaced with fakes that return controlled data, because live Polygon, Redis and cloud credentials were not used. The view, models, `migrate_to_storage` and the storage code ran unmodified. Everything marked **Observed** below is real output from those runs. The script is `run_cases.py`; paths and line numbers refer to the current code.

## Summary

| Type | Critical | High | Medium | Low | Total |
|------|----------|------|--------|-----|-------|
| Product Issues | 1 | 1 | 1 | 0 | 3 |
| Code Issues | 1 | 1 | 1 | 0 | 3 |

---

## Product Issues

### [P1] The success banner does not reflect what was actually migrated

**Severity**: Critical

**Location**: `problems/views.py:228-231` (success message), `problems/polygon_api.py:666-673` (silent skip of incomplete tests)

**Description**:
After a storage migration the user sees one green line and nothing else. The screen never shows how many tests Polygon has, how many were uploaded and how many were skipped. Tests with an empty input or output are skipped with only a log line, and the checker sentence is added whenever a custom checker is detected, whether or not it was uploaded.

**Observed**: Polygon returned 3 tests, with test 2 having an empty output. The screen showed *"Test cases migrated to Amazon S3 successfully. Custom checker 'mychk' was also compiled and uploaded."* Storage held only `01, 01.a, 03, 03.a`. Test 2 was missing and no checker file was uploaded (the source could not be fetched).

**Impact**:
An admin believes the problem is fully migrated while the judge has fewer tests than the setter wrote, or no checker. A wrong solution that would fail the missing test is accepted, and the problem only surfaces later through contestants.

**Suggested Fix**:
Show a migration report on screen: tests on Polygon, tests uploaded, tests skipped (with index and reason), checker uploaded yes/no. Show success only when skipped = 0 and, for custom checkers, when the upload really happened.

**Priority rationale**:
Ranked first because it is wrong data that looks right. The other issues are visible (an error, a wrong count). This one tells the user everything is fine when it is not, and the cost is wrong judging in a contest, which is the product's main job.

---

### [P2] Re-migrating a problem leaves stale test cases in the database

**Severity**: High

**Location**: `problems/views.py:517-548` (test-case sync), `problems/views.py:440-462` (sample sync)

**Description**:
"Migrate Test Description to Database" overwrites existing rows by position and never deletes rows beyond the new count. `Problem.test_case_count` is only updated by the separate "Create/Update problem" button.

**Observed**: I migrated 20 tests to the DB and storage, then changed the source to 12 tests and migrated again:
- Storage had 24 objects (12 pairs), which is correct.
- The DB still had 20 `ProblemTestCase` rows.
- `test_case_count` stayed at 20 until I also pressed "Create/Update problem". It then said 12, while the DB still held 20 rows.

**Impact**:
The DB and storage disagree on the number of tests. Anything reading the DB shows 8 test cases that no longer exist on Polygon. The user gets no message about this.

**Suggested Fix**:
Make the DB sync exact: after upserting by Polygon test index, delete rows that were not in the new set, in the same transaction. Show "12 updated, 8 removed" on screen.

**Priority rationale**:
Second because it affects every re-migration, which is a normal workflow (setters edit problems). It ranks below P1 because the stale rows are in the DB preview, while the judge reads the storage copy that was correct.

---

### [P3] A second problem with the same title cannot be migrated, and the error is a raw database message

**Severity**: Medium

**Location**: `problems/views.py:283` (`slug = slugify(title)`), `problems/models.py:58` (`slug` is `unique=True`)

**Description**:
The slug is made only from the title, and the user cannot change it. A different Polygon problem with the same title hits the unique constraint.

**Observed**: Migrating problem `111` ("Two Sum") worked. Migrating problem `222` ("Two Sum") showed *"Migration failed and all changes have been rolled back. Reason: UNIQUE constraint failed: problems_problem.slug"* (on PostgreSQL the text is "duplicate key value violates unique constraint …"). Only problem `111` existed afterwards.

**Impact**:
Common titles ("Two Sum", "Sum of Digits") block migration. The message names a database column, not the cause or the fix, so a non-developer cannot recover without help.

**Suggested Fix**:
Detect the collision before saving, then either append the Polygon ID to the slug or show an editable slug field with the message "A problem with slug 'two-sum' already exists (Polygon ID 111)."

**Priority rationale**:
Third because it blocks work but fails safely: nothing is corrupted, the user is told it failed, and a developer can work around it. P1 and P2 produce wrong data without warning.

---

## Code Issues

### [C1] The storage migration is not safe to fail, and its recovery code crashes

**Severity**: Critical

**Location**: `problems/polygon_api.py:662-673` (delete, then upload), `problems/views.py:555-557` (compensation call)

**Description**:
`migrate_to_storage` first deletes everything under `test_cases/<id>/` and then uploads the new files one by one. The view's `transaction.atomic()` only protects the database. The error handler calls `api.delete_azure_blob(...)`, a method that does not exist on `PolygonAPI`, and that code also knows nothing about S3.

**Observed**:
- I made an upload fail on the 3rd object during a re-migration of a 5-test problem (10 objects). The screen showed a clean error, but storage now held only `01` and `01.a`. The previous 10 good objects were gone.
- I made a later step fail after a successful upload. The server returned **HTTP 500** from inside the error handler (`AttributeError`), the original error message was lost, and the uploaded files stayed in storage.

**Impact**:
A failed re-migration leaves a live problem with no test files or only some of them. The user sees either a misleading "rolled back" message or a crash page.

**Suggested Fix**:
Upload to a new versioned prefix (for example `test_cases/<id>/v<timestamp>/`), verify the object count, then switch the problem to it and delete the old prefix. Remove the nonexistent `delete_azure_blob` call and make cleanup part of the storage interface.

**Priority rationale**:
First because it is the only issue that can destroy data that was working, and it happens on the normal error path. Each other issue needs a specific condition to do harm. This one needs only a network error during an upload.

---

### [C2] Errors are swallowed in several layers, so failures turn into empty data

**Severity**: High

**Location**:
- `problems/AzureTestcase.py:80-81` and `:102-103` (upload and delete errors only logged)
- `problems/polygon_api.py:399-402` (failed test fetch becomes empty strings)
- `problems/polygon_api.py:625-626` (checker upload errors only logged)
- `problems/polygon_api.py:310-311` (`get_test_cases` returns `[]` on any error)

**Description**:
Each of these `except Exception` blocks logs and continues. The caller cannot tell "no data" from "failed to get data".

**Observed**: Calling `AzureBlobManager.upload_test_case` while the blob client raised "network down" returned normally with no exception. A test whose answer could not be fetched becomes `''` and is later skipped as "incomplete" (see P1).

**Impact**:
This is the root cause behind P1. Network problems and Polygon errors end as a green "success" with fewer files. S3 raises errors correctly, so the two providers behave differently for the same failure.

**Suggested Fix**:
Let errors propagate, or raise a specific `MigrationError` carrying the test index and cause. Catch only exceptions the code can handle (for example `ResourceNotFoundError`).

**Priority rationale**:
Second because fixing it turns hidden failures into visible ones and makes P1 and C1 solvable. It ranks below C1 because swallowed errors lose information, while C1 destroys files.

---

### [C3] One 480-line view and one mixed-responsibility class

**Severity**: Medium

**Location**: `problems/views.py:89-568` (`index`), `problems/polygon_api.py:21-845` (`PolygonAPI`)

**Description**:
`index` handles HTTP, Polygon fetching, parsing, three database migrations, storage and Redis in one function with nesting up to six levels. `PolygonAPI` mixes API calls, Redis caching, g++ compilation and storage migration. The same logic is copied in several places:
- the main-solution fetch at `views.py:156-184` and `:469-494`
- the Redis-first, Polygon-fallback block at `views.py:247-251`, `:425-433` and `:504-512`
- the Redis client setup at `polygon_api.py:695`, `:724`, `:771` and `:823`

Every button also re-runs the full fetch (package download, `problem.info` twice, `problem.checker` three times).

**Impact**:
Each fix touches several copies, and the three migrations cannot be tested separately. The view and parsing code have no tests, which is how the bugs in C1 and P2 went unnoticed.

**Suggested Fix**:
Split into services (`PolygonClient`, `TestCaseCache`, `ProblemRepository`, `StorageMigrator`) and make each `migrate_*` action its own small view. Use one Redis client and fetch Polygon data once per request.

**Priority rationale**:
Third because it causes no wrong behaviour by itself. It is the reason C1 and P2 exist and the main cost of fixing them, so it should be done together with those fixes, not before them.

---

## Edge Case Analysis

Results below come from the runs described at the top of this file.

### Q1

> A Polygon problem has 0 sample test cases but 15 regular test cases. What happens when you migrate this problem?

**Observed**:
- **Create/Update problem:** succeeds (*"Problem 'Two Sum' created in database successfully."*). `test_case_count` is 15 and `SampleTestCase` has 0 rows. No warning is shown.
- **Migrate Test Description to Database:** 15 `ProblemTestCase` rows, all with `is_sample=False`.
- **Migrate to storage:** 30 objects (15 pairs).

The migration works, but the problem ends up with no sample cases, so contestants see no examples. If it had samples from an earlier migration they would stay, because nothing deletes them.

### Q2

> A problem is migrated with 20 test cases. Later, the problem setter removes 8 test cases on Polygon (now 12 remain). The problem is re-migrated. What happens?

**Observed**:
- **Storage:** 24 objects (12 pairs), correct. It is delete-then-upload, so a failure in between leaves it incomplete (C1).
- **Database:** still **20** `ProblemTestCase` rows, 8 stale ones (P2).
- **`test_case_count`:** stays 20 after the two migrate buttons and becomes 12 only after "Create/Update problem" is pressed too.
- **Cache (code reading, not run):** the test cases come from Redis for 30 minutes, so if the user fetched before the setter's change, the old 20 tests are migrated.

### Q3

> Two different Polygon problems have the exact same title: "Two Sum". You migrate the first one successfully. Then you try to migrate the second one. What happens?

**Observed**: The first migration succeeded with slug `two-sum`. The second failed with *"Migration failed and all changes have been rolled back. Reason: UNIQUE constraint failed: problems_problem.slug"*. Only the first problem remains in the database, and the user is offered no alternative slug (P3).

### Q4

> When test cases are saved to the database via "Migrate Test Cases to DB", some data is intentionally discarded. What data is lost? Why might this cause problems?

**Observed** with three tests: test 1 with a 1,002-character input (1,000 digits + 2 newlines), test 2 with an empty input, test 3 normal.
- **Truncation:** the DB kept 260 characters of test 1; storage kept all 1,002. A large test is cut in the middle of a number, which still looks valid.
- **Trailing whitespace:** `rstrip()` removes newlines from the DB copy, so it is not byte-identical to the storage file. This matters for strict checkers.
- **Skipped tests:** test 2 was dropped from the DB and from storage. DB `order` values became 1, 2 while the storage files are `01` and `03`, so the numbering no longer matches.
- **Fields never stored** (code reading): Polygon's `manual` flag and test index.

None of this is shown to the user. Anything that reads the DB copy as if it were the full test (for example a "view tests" page or a re-judge from the DB) will see wrong data.

---

## Notes

- The code issues feed the product issues: C2 (swallowed errors) causes P1, and C3 (duplicated, untested logic) explains P2. Fixing C2 and C1 first removes the most dangerous behaviour.
- I did not test against real Polygon, S3 or Azure, so network timeouts and Polygon rate limits are untested. Redis behaviour was only exercised through its absence, where the code falls back to Polygon correctly.
