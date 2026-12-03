# TODO

## 1. 테이블 제약

`CREATE TABLE`의 `PRIMARY KEY (a, b)`, `UNIQUE (a, b)`, `CHECK`, `FOREIGN KEY (a) REFERENCES t(x)`, 앞에 붙는 `CONSTRAINT name`.

- [x] `nodes.py`: `CreateTable`에 `primary_key`, `uniques`, `checks`, `foreign_keys` 추가
- [x] `parser.py`: 컬럼 정의 뒤에 테이블 제약을 읽음. `check()`와 `foreign_key()` 재사용
- [x] `table.py`: `unique_positions`를 `unique_keys`(컬럼 제약 먼저, 테이블 제약 나중, 같은 키는 첫 번째만)로 바꿈. 컬럼 하나짜리 `INTEGER` 테이블 PK는 rowid 별칭. 복합 PK 컬럼은 NOT NULL
- [x] `catalog.py`: 검증과 `auto_index` 일반화
  - `no such column: x`
  - `table "t" has more than one primary key`
  - `generated columns cannot be part of the PRIMARY KEY`
  - `number of columns in foreign key does not match the number of columns in the referenced table`
  - `unknown column "x" in foreign key definition`
- [x] `database.py`: `read_schema`, `load_auto_index`, `create_table`, `finish_row`를 `unique_keys`에 맞춤
- [x] 테스트: 파서, `sqlite3` 비교, 복합 인덱스 조회(`Table.scan` 횟수), 파일 왕복과 `integrity_check`. 자동 인덱스 번호가 섞이는 `b UNIQUE, unique(a)` 포함. `test_unsupported_tables`에서 `pair` 제거

SQLite 동작: 자동 인덱스 번호는 텍스트 순서(번호가 어긋나면 파일을 읽을 때 인덱스 트리가 뒤바뀜). 하지 않는 것: FK 강제, 제약 안의 `ASC`/`DESC`/`COLLATE`, `PRIMARY KEY (a, a)`.

## 2. 서브쿼리

- [ ] `IN (SELECT ...)`, 스칼라, `EXISTS`, `FROM` 절

## 3. upsert

- [ ] `ON CONFLICT DO UPDATE/NOTHING`

## 4. ALTER TABLE

- [ ] `ADD COLUMN`, `RENAME`: `sqlite_schema`에 저장된 SQL을 고쳐 씀

## 5. CTE

- [ ] `WITH` (서브쿼리 위에 얹음)

## 6. 뷰

- [ ] `CREATE VIEW` (서브쿼리 위에 얹음)

## 7. 에러 정리

- [x] `errors.py`: `SQLError`가 `ValueError` 대신 `Exception`을 상속
- [x] 여러 모듈이 쓰는 메시지(`read_only`, `unique_error`)를 `errors.py`로 모음. AST를 받는 `misuse`, `unsupported`와 `Table`을 받는 `rowid_error`는 제자리
- [x] 흩어진 팩토리(`misuse`, `unsupported`, `rowid_error`, `Lexer.unrecognized`, `Parser.error`의 메시지)와 반복되던 메시지(`no such ...`, `locked`, `tree_too_large` 등)를 `errors.py`로 모음. 팩토리는 AST나 `Table` 대신 문자열을 받음

서브클래스(`IntegrityError`, `OperationalError` 등)는 오류 종류로 분기하는 호출자가 생길 때 판단.

## 8. 삽입 CPU 비용

`bench.py`의 `insert in transaction`: 행당 약 97µs에서 약 60µs로 줄임(`insert in one statement`는 행당 약 17µs). 지금 문장당 비용: 파싱 12~14µs, `Database.insert` 본문과 바인드·인코딩 약 15µs, B-tree 쓰기 약 15µs.

- [x] 리프 끝에 덧붙일 때 캐시된 페이지에 셀만 패치(`BTree.append`), 새 rowid가 `last`보다 크면 중복 탐색 생략
- [x] 덧붙이다 넘치면 기존 페이지는 두고 마지막 셀만 새 페이지로(`split_tail`, `split_root`), 맨 오른쪽 리프는 최소 채움 면제. 순차 삽입 때 리프가 가득 참
- [x] `BTree.last`가 노드를 복사하지 않고 캐시된 파싱 결과를 씀(문장당 약 2µs)
- [ ] `balance`의 `used()` 합산(문장당 약 2µs), 렉서·파서(약 12µs): 함수 하나가 아니라 토큰 12개마다 드는 비용이 퍼져 있어 한 방에 줄일 곳이 없음

## 9. `code-convention.md` 개선

`git log` 72개 커밋과 현재 코드를 대조한 결과: 규칙 위반은 거의 없음(주석은 출처 URL 2줄과 `pager.py:115`의 `# pyrefly: ignore[missing-attribute]` 한 줄, `else`는 한 줄짜리 5곳, 130자 초과 0줄). 고칠 곳은 빠진 규칙과 모호한 규칙.

- [ ] helper 규칙 추가: 호출 지점이 한 곳인 함수는 호출자에 합침. 예외는 파서 규칙 메서드, `FUNCTIONS`/`OPERATIONS` 테이블 항목, 공개 진입점. 중복을 피하려고 helper를 만들기 전에 중복이 필요 없는 방법을 먼저 찾음. 근거: `7e17a00` 분리 → `12d8a3b` 평탄화, `fb7124e` 에러 팩토리 모음 → 호출 한 곳짜리 다시 인라인
- [ ] `match`와 `if` 선택 기준을 구체화. 근거: `dd6065a` `match`를 `if`로 → `9c4dda9` parser의 `match` 복원
- [ ] 한 줄 문장 허용 범위 명시: `a; b`, `if ...: a; continue`, 한 줄 `else: x`(현재 5곳)
- [ ] 주석 예외를 규칙에 적음: 출처 URL(`tokens.py`, `keywords.py` 첫 줄)과 도구 억제 주석(`pager.py:115`). 또는 URL 두 줄을 지우고 억제는 `pyproject.toml` 설정으로 옮김
- [ ] 기본 인자에 함수 호출 금지(ruff B008)와 모듈 상수(`NULL = Literal(None)`) 위치 규칙
- [ ] 함수 길이 상한은 필요할 때 정함. 지금은 `select` 47줄이 유일한 40줄 초과
- [ ] "SQLite 메시지 문구" 규칙이 `code-convention.md`와 `CLAUDE.md` Architecture에 겹쳐 있음. 한 곳만 남김
- [ ] `CLAUDE.md`의 "Do only what was asked"와 정리 규칙이 충돌하지 않게, 무관한 helper 정리는 요청이 있을 때만 한다고 정함

## 10. `testing.md` 개선

`git log`와 `tests/`(10개 파일, 3813줄)를 대조한 결과: 규칙은 대체로 지켜지고 있음. 빠진 규칙과 어긋난 곳이 있음.

- [ ] 임시 파일 정리: 규칙은 `addCleanup`인데 `test_index.py:119`, `test_main.py:45`, `test_main.py:51`은 `with tempfile.TemporaryDirectory()`를 씀. 규칙을 "`with`도 허용"으로 바꾸거나 세 곳을 `addCleanup`으로 맞춤
- [ ] 중복 테스트 규칙 추가: 같은 동작을 두 번 검증하거나 관찰할 수 없는 동작을 지키는 테스트는 만들지 않음. 근거: `0ef3b76`, `8af690a`가 중복·무의미 테스트를 뒤늦게 지움, `17ed8bd`가 규칙에 맞게 일괄 수정
- [ ] 환경 의존 테스트 규칙 추가: 루트 권한, OS 등 환경에 따라 달라지는 테스트는 건너뛰는 조건을 명시. 근거: `68ad21e`
- [ ] `assertRaises`에서 메시지를 확인하지 않는 곳(`test_database.py:1082`, `1137`, `1153`, `1160`, `1634`, `test_main.py:55`)은 크래시·인터럽트 주입이라 예외를 규칙에 적음
- [ ] `sqlite3` 비교는 `test_btree`, `test_database`, `test_index`, `test_pager`에만 있음. 어느 파일에서 비교해야 하는지(데이터 출력이 있는 테스트) 범위를 적음
- [ ] 파일 크기: `test_database.py`가 1918줄, 테스트 148개, `TestCase` 37개. 새 테스트를 어느 클래스에 넣는지 기준이 없음. 분할 기준 또는 클래스 배치 규칙 추가
- [ ] 워크플로 "Commit and push as `CLAUDE.md` says"가 세션이 지정한 개발 브랜치와 충돌해 `main`에 push된 일이 있음. push 대상 브랜치를 명시
- [ ] `bench.py`가 행 수를 단언하는데 `testing.md`에 언급이 없음. 벤치 변경 때 `bench.py`를 실행하는지 정함
- [ ] 워크플로의 "`TODO.md` 항목을 체크"와 새 항목 추가 시점(일을 시작할 때 / 끝낼 때)을 정함

## 11. `CLAUDE.md`와 `.claude/rules/` 규칙 점검

모순, 중복, 모호함, 실현 불가능으로 나눠 적음. 고칠 방향은 항목마다 붙임.

모순
- [ ] 커밋 메시지는 "본문·트레일러 없음"인데 하네스는 `Co-Authored-By`와 세션 링크 트레일러를 붙이라고 함. 하네스 지침보다 `CLAUDE.md`가 우선이라고 명시하거나 트레일러를 허용
- [ ] "commit and push without asking"과 세션이 지정한 개발 브랜치가 충돌해 `main`에 push된 일이 있음. push 대상 브랜치 규칙을 적고, 지정 브랜치가 있으면 그쪽으로만 push한다고 명시
- [ ] "`HEAD`를 움직이는 명령 금지"는 브랜치 전환(`git checkout <branch>`, `git switch`), `merge`, `pull`, `cherry-pick`, `revert`까지 포함하는데, push가 거절되면 `merge`로 해결하라는 하네스 지침과 충돌. 금지 목록을 명령 이름으로 열거하고 브랜치 전환·`merge`·`stash`·`restore`의 허용 여부를 적음
- [ ] "Any other git operation ... needs approval"에 브랜치 생성이 들어가는지 불명확. 지정 브랜치로 push하려면 브랜치를 만들어야 함
- [ ] "Do only what was asked"와 `testing.md`의 "테스트를 같은 변경에 작성", "`TODO.md` 항목 체크"가 충돌해 보임. 이 둘은 요청에 포함된 작업이라고 적음
- [ ] 코드 주석 금지인데 `pager.py:115`에 `# pyrefly: ignore`가 있고 출처 URL 주석 2줄이 있음 (섹션 9와 같은 항목)
- [ ] `Keyword as K`, `TokenKind as T` 별칭 규칙을 `lexer.py`(`TokenKind`), `tests/test_keywords.py`와 `tests/test_lexer.py`(`Keyword`)가 따르지 않음. 규칙이 틀렸거나 코드가 틀림. 이 파일들이 예외인 이유를 적거나 맞춤
- [ ] "SQLite 메시지 문구로 `SQLError`"와 "SQLite 괴벽(에러 우선순위)은 따르지 않음"의 경계가 불명확. 어떤 메시지를 맞추고 어떤 것을 맞추지 않는지 기준 추가
- [ ] `CLAUDE.md` Scope의 "Triggers, views, CTEs ... wait until asked for"와 `TODO.md` 2~6번(서브쿼리, upsert, `ALTER`, CTE, 뷰)이 같은 일을 다르게 말함. `TODO.md`에 있으면 요청된 것인지 정함

중복
- [ ] "SQLError for damaged file contents"가 `code-convention.md` Errors와 `CLAUDE.md` Architecture에 둘 다 있음
- [ ] "커밋·push는 `CLAUDE.md`에 따른다"가 `testing.md` Workflow에 한 번 더 있음. 한 곳만 남김
- [ ] `ruff check`와 `pyrefly check`가 `CLAUDE.md` Commands, `testing.md` Workflow, pre-commit 훅 세 곳에 있음
- [ ] `testing.md`의 "파일 helper는 자기 `*TestCase`에 둔다", "그 파일의 `assert_*`를 재사용", "lexer 테스트는 `LexerTestCase` helper"가 모두 같은 말의 변형. 하나로 합침
- [ ] `CLAUDE.md` Architecture가 코드를 그대로 설명해 코드와 어긋남. 예: "joins are nested loops"인데 `7e1c86f`에서 hash join(`planner.hash_join`)이 생김. 구현 세부는 지우고 모듈 역할만 남김
- [ ] `AGENTS.md`는 `@CLAUDE.md`만 있어서 `.claude/rules/`는 Claude Code가 아닌 에이전트에는 읽히지 않음. "Both load automatically"는 Claude Code에만 맞음. `AGENTS.md`에도 `@.claude/rules/...`를 넣거나 규칙을 `CLAUDE.md`로 옮김

모호함
- [ ] "When a task is finished and its checks pass"의 "checks"가 무엇인지 정의가 없음(`pytest`, `ruff`, `pyrefly` 전부인지 훅이 돌리는 것만인지). "task"의 범위도 같음
- [ ] "Use `:=` ... Keep `=` when `:=` would bury the name"은 판단 기준이 주관적. 예시를 하나씩 넣음
- [ ] "Prefer `match`"와 "Prefer lookup tables"가 둘 다 dispatch 규칙이라 어느 쪽이 우선인지 모름
- [ ] "Write one-expression functions on one line"의 "표현식" 범위가 불명확(람다, 조건식, 컴프리헨션 포함 여부)
- [ ] "Compare rows with `sqlite3`, types included"의 적용 범위와, `sqlite3`와 의도적으로 다른 동작에 대한 처리가 없음
- [ ] "Run `integrity_check` on valid SQLite files"에서 "valid"한 파일이 어떤 파일인지 불명확
- [ ] "Test that a failed statement changes nothing"을 모든 문장 종류에 적용하는지 쓰기 문장에만 하는지 불명확
- [ ] "Write the tests yourself"의 "yourself"가 서브에이전트 사용을 막는지 불명확
- [ ] "Declare shared SQL in a class-level `setup` list"는 `test_database.py`(22곳)에만 해당. 범위를 적음

실현 불가능
- [ ] "Do not write comments in code"는 도구 억제 주석이 필요한 경우(`pager.py:115`의 `msvcrt` 속성)를 막음. `pyproject.toml`의 `[[tool.pyrefly.sub-config]]` 같은 설정 방식으로 대체할 수 있는지 확인하거나 예외를 적음
- [ ] `CLAUDE.md`는 "pre-commit hook runs `ruff check` and `pyrefly check`"라고 하지만 `.git/hooks`에는 훅이 설치돼 있지 않음. 클라우드 세션에서는 `uv run pre-commit install`이 필요함. 훅이 있다고 가정하지 말고 설치 단계를 적음
- [ ] "After every commit, read `git log --oneline -3` and `git status --short`"는 규칙을 지키려면 매 커밋마다 명령 두 개를 더 실행해야 하고 훅이 대신해 주지 않음. 지금처럼 사람이 규칙으로 요구하는 게 맞는지, 커밋 직후 출력으로 대체할 수 있는지 정함
- [ ] "Never run `git checkout` on a commit"은 커밋을 지정하는 경우만 막는 건지 모든 `checkout`을 막는 건지 불명확. 하네스는 병합 실패 시 `git checkout --detach`를 쓰라고 함

## 필요해지면

- 트리거, 윈도우 함수, `PRAGMA`, `ATTACH`, WAL, `WITHOUT ROWID`
