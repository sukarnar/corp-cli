---
name: plsql-tests
description: Write test scripts for Oracle PL/SQL packages, procedures, functions and triggers, and run them. Use when asked to test, check or cover PL/SQL code.
---
A test script is one file, `tests/test_NAME.sql`, holding exactly one anonymous PL/SQL block. It needs no test framework and installs nothing. Everything it changes is rolled back.

## Before writing

1. Read the source: the package specification, the body, and the tables it uses. Never guess a parameter, column or error number. If you cannot find the source, ask for it.
2. Check that the code can be tested safely. If it contains COMMIT, PRAGMA AUTONOMOUS_TRANSACTION, EXECUTE IMMEDIATE, or sends mail, files or web requests, a rollback cannot undo that. Say so, and do not write tests that reach that code unless the user agrees.
3. List the cases first: a normal case, the limits (0, 1, highest, one beyond), NULL for each parameter, no rows and many rows, and every error the code raises.

Take the expected values from the requirements, comments or the user, and work them out by hand. If the only source is the code itself, say that the test records what the code does now, not that this is right.

## Template

Copy this. Keep `say`, `ok`, `eq` and `crashed` unchanged, because the test runner reads their output. Replace the two example tests.

```sql
declare
  procedure say(p_text varchar2) is
  begin
    dbms_output.put_line(replace(replace(p_text, chr(13)), chr(10), ' '));
  end;

  procedure ok(p_name varchar2, p_condition boolean, p_detail varchar2 default null) is
  begin
    if p_condition then
      say('PASS: ' || p_name);
    else
      say('FAIL: ' || p_name || ' ' || p_detail);
    end if;
  end;

  procedure eq(p_name varchar2, p_expected varchar2, p_actual varchar2) is
  begin
    ok(p_name,
       p_expected = p_actual or (p_expected is null and p_actual is null),
       '(expected ' || nvl(p_expected, 'NULL') || ', got ' || nvl(p_actual, 'NULL') || ')');
  end;

  procedure crashed(p_name varchar2) is
  begin
    say('ERROR: ' || p_name || ' ' || sqlerrm || ' ' || dbms_utility.format_error_backtrace);
  end;

  -- A result
  procedure test_discount is
  begin
    insert into customers (id, name, status) values (-1, 'Test', 'GOLD');
    eq('gold customer gets 10 percent', 90, order_api.net_price(p_customer_id => -1, p_price => 100));
    rollback;
  exception
    when others then
      rollback;
      crashed('test_discount');
  end;

  -- An expected error
  procedure test_negative_price is
    l_price number;
  begin
    begin
      l_price := order_api.net_price(p_customer_id => -1, p_price => -5);
      ok('negative price is refused', false, '(no error was raised)');
    exception
      when others then
        eq('negative price is refused', -20001, sqlcode);
    end;
    rollback;
  exception
    when others then
      rollback;
      crashed('test_negative_price');
  end;
begin
  test_discount;
  test_negative_price;
end;
/
```

## Rules

- One procedure per case, named `test_...`, and called in the main block. Each creates its own data and ends with `rollback`, also in its exception handler.
- Do not depend on rows that happen to be in the database. Insert your own, with negative or clearly unused keys.
- Name what is expected: `gold customer gets 10 percent`, not `test 1`.
- Compare dates as text with a fixed format: `to_char(l_date, 'YYYY-MM-DD HH24:MI:SS')`. Never compare with `sysdate` exactly.
- For procedures, check the rows they changed, and that other rows did not change.
- Count rows with `select count(*) into l_count ...`, which never raises NO_DATA_FOUND.
- Use only ASCII characters; write others with `unistr('\00E9')`.
- The runner refuses COMMIT, EXECUTE IMMEDIATE, PRAGMA AUTONOMOUS_TRANSACTION, Oracle packages that reach outside the database, a second block, and lines that hold only `/` or `.` or start with `@`, `!`, `$` or `#`.

## Running

Call the `plsql_test` tool with the file. In Code mode, call `run_project_tests` instead: it compiles the source files in the development database, then runs every `tests/test_*.sql`. If you have neither tool, say that the tests were not run, and stop. Never run them another way.

- `PASS`: the check was right.
- `FAIL`: the code gave a different result. Find out whether the test or the code is wrong, and say why. **Never change an expected value only to make a test pass.**
- `ERROR`: the test itself stopped. Often a mistake in its data, such as a missing required column.
- `COMPILE ERROR`: the source does not compile, and no test ran. The line is that of the source file.
- `STOPPED`: nothing was compiled, usually because somebody else changed the code in the database. Change nothing, tell the user what the message says, and stop. Never use `--accept` or `--restore` yourself.
- `REFUSED`: the script holds something that is not allowed. The message says what.
- `NOT FINISHED`: the script did not compile or the connection failed. The message has the ORA- or PLS- number.

Correct mistakes in the test script and run it again, at most 5 times. Do not change the code under test, unless the user asked for a change of it; describe the problem and suggest a fix.

At the end give the file, the RESULT line exactly as the tool returned it, each failure with its likely cause, and what is not covered. Never say that tests passed unless the tool said so.
