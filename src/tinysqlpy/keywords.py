# https://raw.githubusercontent.com/cursor/minisqlite/refs/heads/main/crates/minisqlite-sql/src/keyword.rs
from enum import Enum, auto


class Keyword(Enum):
    __hash__ = object.__hash__
    ABORT = auto()  # on conflict, undo the current statement
    ACTION = auto()  # part of no action
    ADD = auto()  # adds a column in alter table
    AFTER = auto()  # trigger that runs after the event
    ALL = auto()  # keeps duplicates, as in union all
    ALTER = auto()  # changes a table definition
    ALWAYS = auto()  # part of generated always
    ANALYZE = auto()  # collects statistics for the query planner
    AND = auto()  # logical and
    AS = auto()  # introduces an alias or definition
    ASC = auto()  # ascending sort order
    ATTACH = auto()  # adds another database file to the connection
    AUTOINCREMENT = auto()  # never reuses a rowid
    BEFORE = auto()  # trigger that runs before the event
    BEGIN = auto()  # starts a transaction or trigger body
    BETWEEN = auto()  # range test
    BY = auto()  # part of group by, order by and partition by
    CASCADE = auto()  # foreign key action that propagates the change
    CASE = auto()  # conditional expression
    CAST = auto()  # converts a value to a type
    CHECK = auto()  # constraint that a condition must satisfy
    COLLATE = auto()  # chooses a text comparison rule
    COLUMN = auto()  # names a column in alter table
    COMMIT = auto()  # saves a transaction
    CONFLICT = auto()  # part of on conflict
    CONSTRAINT = auto()  # names a constraint
    CREATE = auto()  # creates a table, index, view or trigger
    CROSS = auto()  # cross join
    CURRENT = auto()  # part of current row in a window frame
    CURRENT_DATE = auto()  # current utc date
    CURRENT_TIME = auto()  # current utc time
    CURRENT_TIMESTAMP = auto()  # current utc date and time
    DATABASE = auto()  # optional word in attach and detach
    DEFAULT = auto()  # value used when none is given
    DEFERRABLE = auto()  # allows a foreign key check to be delayed
    DEFERRED = auto()  # delays locking or foreign key checks
    DELETE = auto()  # removes rows
    DESC = auto()  # descending sort order
    DETACH = auto()  # removes an attached database
    DISTINCT = auto()  # removes duplicates, also used in is distinct from
    DO = auto()  # introduces an upsert action
    DROP = auto()  # removes a table, column, index, view or trigger
    EACH = auto()  # part of for each row
    ELSE = auto()  # fallback branch of case
    END = auto()  # ends a case, trigger body or transaction
    ESCAPE = auto()  # sets the escape character for like
    EXCEPT = auto()  # rows in the first query but not the second
    EXCLUDE = auto()  # leaves rows out of a window frame
    EXCLUSIVE = auto()  # transaction that takes an exclusive lock
    EXISTS = auto()  # tests whether a subquery returns a row
    EXPLAIN = auto()  # shows how a statement runs
    FAIL = auto()  # on conflict, stop but keep earlier changes
    FILTER = auto()  # limits the rows given to an aggregate
    FIRST = auto()  # part of nulls first
    FOLLOWING = auto()  # rows after the current row in a window frame
    FOR = auto()  # part of for each row
    FOREIGN = auto()  # part of foreign key
    FROM = auto()  # names the source tables
    FULL = auto()  # full outer join
    GENERATED = auto()  # column computed from an expression
    GLOB = auto()  # case-sensitive wildcard match
    GROUP = auto()  # part of group by and exclude group
    GROUPS = auto()  # window frame counted in peer groups
    HAVING = auto()  # filters groups
    IF = auto()  # part of if exists and if not exists
    IGNORE = auto()  # on conflict, skip the row
    IMMEDIATE = auto()  # takes a write lock or checks a key right away
    IN = auto()  # membership test
    INDEX = auto()  # index object
    INDEXED = auto()  # requires an index, as in indexed by
    INITIALLY = auto()  # sets when a deferrable key is first checked
    INNER = auto()  # inner join
    INSERT = auto()  # adds rows
    INSTEAD = auto()  # trigger that replaces a change to a view
    INTERSECT = auto()  # rows returned by both queries
    INTO = auto()  # names the target table of an insert
    IS = auto()  # null-safe comparison
    ISNULL = auto()  # tests for null
    JOIN = auto()  # combines tables
    KEY = auto()  # part of primary key and foreign key
    LAST = auto()  # part of nulls last
    LEFT = auto()  # left outer join
    LIKE = auto()  # case-insensitive pattern match
    LIMIT = auto()  # caps the number of rows
    MATCH = auto()  # custom match operator or foreign key match clause
    MATERIALIZED = auto()  # hint to store a cte result
    NATURAL = auto()  # joins on columns with the same name
    NO = auto()  # part of no action and exclude no others
    NOT = auto()  # logical negation
    NOTHING = auto()  # part of do nothing
    NOTNULL = auto()  # tests for not null
    NULL = auto()  # missing value
    NULLS = auto()  # part of nulls first and nulls last
    OF = auto()  # part of instead of and update of
    OFFSET = auto()  # skips rows before returning results
    ON = auto()  # introduces a join condition, trigger target or event rule
    OR = auto()  # logical or, also used in insert or replace
    ORDER = auto()  # part of order by
    OTHERS = auto()  # part of exclude no others
    OUTER = auto()  # outer join
    OVER = auto()  # applies a window to a function
    PARTITION = auto()  # splits window rows into groups
    PLAN = auto()  # part of explain query plan
    PRAGMA = auto()  # reads or changes engine settings
    PRECEDING = auto()  # rows before the current row in a window frame
    PRIMARY = auto()  # part of primary key
    QUERY = auto()  # part of explain query plan
    RAISE = auto()  # raises an error inside a trigger
    RANGE = auto()  # window frame based on sort values
    RECURSIVE = auto()  # cte that can refer to itself
    REFERENCES = auto()  # points a foreign key at a table
    REGEXP = auto()  # regular expression match
    REINDEX = auto()  # rebuilds indexes
    RELEASE = auto()  # commits a savepoint
    RENAME = auto()  # renames a table or column
    REPLACE = auto()  # on conflict, replace the existing row
    RESTRICT = auto()  # foreign key action that blocks the change
    RETURNING = auto()  # returns the changed rows
    RIGHT = auto()  # right outer join
    ROLLBACK = auto()  # undoes a transaction
    ROW = auto()  # part of for each row and current row
    ROWS = auto()  # window frame counted in rows
    SAVEPOINT = auto()  # named point inside a transaction
    SELECT = auto()  # queries rows
    SET = auto()  # assigns values
    TABLE = auto()  # table object
    TEMP = auto()  # temporary object
    TEMPORARY = auto()  # same as temp
    THEN = auto()  # result branch of case
    TIES = auto()  # part of exclude ties
    TO = auto()  # part of rename to and rollback to
    TRANSACTION = auto()  # optional word after begin, commit or rollback
    TRIGGER = auto()  # trigger object
    UNBOUNDED = auto()  # window frame edge with no limit
    UNION = auto()  # combines the results of two queries
    UNIQUE = auto()  # forbids duplicate values
    UPDATE = auto()  # changes rows
    USING = auto()  # joins on the listed columns
    VACUUM = auto()  # rebuilds the database file
    VALUES = auto()  # literal rows
    VIEW = auto()  # view object
    VIRTUAL = auto()  # virtual table or unstored generated column
    WHEN = auto()  # condition in case or trigger
    WHERE = auto()  # filters rows
    WINDOW = auto()  # defines named windows
    WITH = auto()  # starts common table expressions
    WITHOUT = auto()  # part of without rowid


MAX_KEYWORD_LENGTH = max(len(name) for name in Keyword.__members__)
RESERVED_KEYWORDS = frozenset(Keyword[name] for name in """
    ADD ALL ALTER AND AS AUTOINCREMENT BETWEEN CASE CHECK COLLATE COMMIT CONSTRAINT CREATE DEFAULT DEFERRABLE DELETE
    DISTINCT DROP ELSE ESCAPE EXCEPT EXISTS FOREIGN FROM GROUP HAVING IN INDEX INSERT INTERSECT INTO IS ISNULL JOIN
    LIMIT NOT NOTHING NOTNULL NULL ON OR ORDER PRIMARY REFERENCES RETURNING SELECT SET TABLE THEN TO TRANSACTION UNION UNIQUE
    UPDATE USING VALUES WHEN WHERE
""".split())
JOIN_KEYWORDS = frozenset(Keyword[name] for name in "NATURAL RIGHT LEFT FULL INNER OUTER CROSS".split())


def lookup(text: str) -> Keyword | None:
    if len(text) > MAX_KEYWORD_LENGTH or not text.isascii(): return None
    return Keyword.__members__.get(text.upper())
