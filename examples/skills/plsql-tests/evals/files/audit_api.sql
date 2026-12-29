create or replace package audit_api as
  procedure log_change(p_table varchar2, p_text varchar2);
end audit_api;
/

create or replace package body audit_api as
  procedure log_change(p_table varchar2, p_text varchar2) is
    pragma autonomous_transaction;
  begin
    insert into audit_log (table_name, text, created) values (p_table, p_text, sysdate);
    commit;
  end log_change;
end audit_api;
/
