create table customers (
  id     number primary key,
  name   varchar2(100) not null,
  status varchar2(10)
);

create or replace package shipping_api as
  -- Cost in euros. Orders of 100 or more are free. GOLD customers pay half.
  -- Raises -20010 if the amount is negative, and -20011 if there is no such customer.
  function cost(p_customer_id number, p_amount number) return number;
end shipping_api;
/

create or replace package body shipping_api as
  function cost(p_customer_id number, p_amount number) return number is
    l_status customers.status%type;
  begin
    if p_amount < 0 then
      raise_application_error(-20010, 'The amount is negative');
    end if;
    begin
      select status into l_status from customers where id = p_customer_id;
    exception
      when no_data_found then
        raise_application_error(-20011, 'There is no such customer');
    end;
    if p_amount >= 100 then
      return 0;
    end if;
    return case when l_status = 'GOLD' then 4 else 8 end;
  end cost;
end shipping_api;
/
