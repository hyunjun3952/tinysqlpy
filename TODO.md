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

## 필요해지면

- 트리거, 윈도우 함수, `PRAGMA`, `ATTACH`, WAL, `WITHOUT ROWID`
