# TODO

## 1. 메모리 DB 마무리 (완료)

- [x] 제약 실행: `PRIMARY KEY`(`INTEGER PRIMARY KEY`는 rowid, 자동 번호), `UNIQUE`, `CHECK`
- [x] `COLLATE`, 생성 컬럼 실행
- [x] `rowid`를 직접 지정하는 `INSERT`
- [x] 식 평가: `IN`, `BETWEEN`, `LIKE`, `GLOB`

## 2. 문장 넓히기 (완료)

- [x] `DROP TABLE`
- [x] `UPDATE`
- [x] `DELETE`
- [x] `ORDER BY`
- [x] `LIMIT`

## 3. 저장 계층 (Python) (완료)

메모리의 `Table`을 교체한다.

- [x] file format
- [x] pager
- [x] B-tree
- [x] rollback journal

## 4. 기능 확장 (완료)

- [x] 트랜잭션: `BEGIN`, `COMMIT`, `ROLLBACK`
- [x] 집계 함수와 `GROUP BY`
- [x] `JOIN`
- [x] `CREATE INDEX` (`UNIQUE`, `PRIMARY KEY`의 자동 인덱스 포함)

## 5. 표현식 확장 (완료)

- [x] 스칼라 함수: `abs`, `length`, `lower`, `upper`, `typeof`, `substr`, `trim`, `replace`, `instr`, `round`, `coalesce`, `ifnull`, `nullif`, `iif`, `min`/`max`
- [x] `CAST`, `CASE`
- [x] 파일 잠금: 한 연결만 파일을 열 수 있음

## 필요해지면

- 테이블 제약(`PRIMARY KEY (a, b)` 등)
- 트리거, 뷰, CTE, 윈도우 함수, 서브쿼리, `ALTER`, `PRAGMA`, `ATTACH`, upsert, WAL
