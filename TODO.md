# TODO

## 1. 메모리 DB 마무리 (다음 작업)

- [x] 제약 실행: `PRIMARY KEY`(`INTEGER PRIMARY KEY`는 rowid, 자동 번호), `UNIQUE`, `CHECK`
- [ ] `COLLATE`(완료), 생성 컬럼 실행 (지금은 `unsupported constraint` 오류)
- [x] `rowid`를 직접 지정하는 `INSERT`
- [x] 식 평가: `IN`, `BETWEEN`, `LIKE`, `GLOB`

## 2. 문장 넓히기

- [ ] `DROP TABLE`
- [ ] `UPDATE`
- [ ] `DELETE`
- [ ] `ORDER BY`
- [ ] `LIMIT`

## 3. 저장 계층 (Python)

메모리의 `Table`을 교체한다.

- [ ] file format
- [ ] pager
- [ ] B-tree
- [ ] rollback journal

## 4. 기능 확장

- [ ] 트랜잭션: `BEGIN`, `COMMIT`, `ROLLBACK`
- [ ] 집계 함수와 `GROUP BY`
- [ ] `JOIN`
- [ ] `CREATE INDEX`

## 필요해지면

- 함수 호출, `CAST`, `CASE`
- 테이블 제약(`PRIMARY KEY (a, b)` 등)
- 트리거, 뷰, CTE, 윈도우 함수, 서브쿼리, `ALTER`, `PRAGMA`, `ATTACH`, upsert, WAL
