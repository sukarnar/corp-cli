---
name: database
description: Explore Oracle tables, write SELECT queries and check slow SQL over a read-only connection. Use for questions about tables, columns, keys, data, SQL, queries, execution plans or indexes.
---
## Our database

- Connection: (none; ask, or show the list)
- Schemas that matter: (none)
- Large tables, never read without a filter: (none)
- Good to know: (none; for example "ORDERS.STATUS 9 means cancelled", "amounts are in cents")

## Tools

| Wanted | Tool |
|---|---|
| Connect, once for each chat | `oracle_connect`. For the names: `oracle_list-connections` |
| Columns, keys and indexes of a table | `oracle_run-sqlcl` with `INFO OWNER.TABLE` |
| Source of a view, or the full definition of a table | `oracle_run-sqlcl` with `DDL OWNER.NAME` |
| Estimated execution plan, without running the query | `oracle_run-sqlcl` with `PLAN SELECT ...` |
| A query | `oracle_run-sql` with one SELECT or WITH |

- Changes, PL/SQL and most `DBMS_` packages are refused.
- Comments are removed before a query is sent, **also hints** such as `/*+ INDEX(...) */`. So you cannot test a hint.
- End every query that returns rows with `FETCH FIRST 50 ROWS ONLY`, unless it returns one row or the user wants more.
- "Table or view does not exist" can also mean that the account may not see it. Say both.
- You have about 20 steps for each message of the user. For large questions, stop after a part, report it and ask whether to go on.

## Find tables

Replace the words in capitals inside the quotes. Tables by name or comment:

```sql
SELECT t.owner, t.table_name, t.num_rows, c.comments
FROM all_tables t
LEFT JOIN all_tab_comments c ON c.owner = t.owner AND c.table_name = t.table_name
WHERE t.owner = 'OWNER' AND (t.table_name LIKE '%WORD%' OR UPPER(c.comments) LIKE '%WORD%')
ORDER BY t.table_name FETCH FIRST 50 ROWS ONLY
```

Tables by column name:

```sql
SELECT owner, table_name, column_name, data_type
FROM all_tab_columns
WHERE owner = 'OWNER' AND column_name LIKE '%WORD%'
ORDER BY table_name, column_id FETCH FIRST 50 ROWS ONLY
```

Views are in `all_views`. Use what the user calls things, and also its likely short forms, such as CUST for customer.

## Explain a table

1. `INFO OWNER.TABLE` for columns, keys and indexes. For a view, `DDL OWNER.NAME`.
2. The comments of its columns:

```sql
SELECT column_name, comments FROM all_col_comments
WHERE owner = 'OWNER' AND table_name = 'TABLE' AND comments IS NOT NULL
```

3. The tables that refer to it:

```sql
SELECT k.owner, k.table_name, k.constraint_name
FROM all_constraints k
JOIN all_constraints p ON p.owner = k.r_owner AND p.constraint_name = k.r_constraint_name
WHERE k.constraint_type = 'R' AND p.owner = 'OWNER' AND p.table_name = 'TABLE'
ORDER BY k.table_name
```

Report: what one row stands for, the key, the important columns, and how it connects to other tables. Mark meanings you took only from a name as a guess. Do not show rows of data unless the user asks: they may be personal, and the structure is usually enough.

## Write a query

1. Say in one sentence what the query will return: one row for each what, over which period, with which filters. If the question can be read in two ways that give different numbers, ask.
2. Look up all tables and the way they connect with `INFO`. Join over foreign keys. Without one, say that you guessed the join.
3. Check before you run it:
   - Joining to a table with several rows for each key multiplies sums and counts. Add up first in a subquery.
   - `NOT IN` finds nothing if the subquery returns a NULL. Use `NOT EXISTS`.
   - A condition in WHERE on the second table of a LEFT JOIN turns it into a normal join. Put it into ON.
   - A DATE has a time. For a day or month use `d >= DATE '2026-01-01' AND d < DATE '2026-02-01'`, not BETWEEN and not `TRUNC(d) = ...`.
   - Compare values of the same type: text with text, numbers with numbers.
4. For a large table (see `num_rows` in `all_tables`), look at the `PLAN` first if it is allowed. If it reads the whole table, tell the user before you run it.
5. Run it, and check that the result makes sense: number of rows, empty values, duplicates.
6. Give the query in a code block, the result, and what you assumed. For a program or report, use bind variables such as `:from_date` in the version you hand over.

## Check a slow query

Do not run the slow query. Its plan and the statistics are enough to start.

1. Get the full SQL. If it is in a file of the working folder, read it. Ask how long it takes, how many rows it should return, and since when it is slow.
2. `PLAN` and the query. For bind variables such as `:id`, put in typical values, and say so: the real plan can differ. If `PLAN` is refused, tell the user about the setting `plans = true`, and go on with steps 3 and 4.
3. For each table: `INFO`, and its statistics:

```sql
SELECT table_name, num_rows, blocks, last_analyzed, stale_stats
FROM all_tab_statistics
WHERE owner = 'OWNER' AND table_name IN ('TABLE1', 'TABLE2') AND partition_name IS NULL
```

4. Look for these signs, in the plan and in the SQL:

| Sign | Likely cause | What to suggest |
|---|---|---|
| TABLE ACCESS FULL, but few rows are needed | No fitting index, or it cannot be used | See the next three lines, then an index |
| A function around a column, such as `TRUNC(d)` or `UPPER(name)` | The normal index is not used | A range on the column itself, or an index on the function |
| `TO_NUMBER` or `INTERNAL_FUNCTION` in the predicates that is not in the SQL | Two types are compared | Give the value in the type of the column |
| `LIKE '%x'`, or only the second column of an index is used | The index has no start to search from | Another condition, or an index with the column first |
| NESTED LOOPS around a full scan or many rows | The rows were estimated too low, or an index on the join column is missing | Check statistics and the index |
| MERGE JOIN CARTESIAN | A join condition is missing | Add it |
| Rows in the plan far from the real number | Old or missing statistics | Ask the DBA to gather them |
| TABLE ACCESS FULL, and most rows are needed | That is often right | Read less: fewer columns, a shorter period |
| The same table several times | Repeated subqueries | One pass with analytic functions or CASE |

5. Write the better query. Run `PLAN` for it too, and compare what it does, not only the cost. **Cost and time in a plan are estimates.** Never promise a number of seconds.
6. Check that the new query returns the same rows, also with NULLs and duplicates. If you are not sure, say where it could differ.

If the user gives a SQL_ID of a query that ran recently, this shows the plan that was really used. The account needs special rights for it; if it fails, the DBA can run it:

```sql
SELECT plan_table_output FROM TABLE(DBMS_XPLAN.DISPLAY_CURSOR('SQL_ID', NULL, 'TYPICAL'))
```

Report: the main cause and the line of the plan that shows it, the new query, then other suggestions with their price. An index costs space and slows down every insert and update, and other queries may change their plan. Write its CREATE INDEX statement for the DBA, to be tested outside production first.

## Never do

- Query `DBA_HIST_...` views or `V$ACTIVE_SESSION_HISTORY`: they need the Diagnostics Pack, which costs extra. Ask the user to check the licence with the DBA
- Look into tables with passwords, keys or salaries unless the user asked for exactly that
- Count or read a very large table only to see how big it is; `num_rows` is enough
- Say that a change will make it faster without saying that it has to be tested
