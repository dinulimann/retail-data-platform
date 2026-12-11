# LongTransactionOnPOS

**Means:** a write transaction in the POS database has been open for more than
two minutes.

**Impact:** extraction reads only below `MIN_ACTIVE_ROWVERSION()`, the oldest
rowversion still held by an open transaction. While this one stays open,
nothing newer can be extracted: store sales stop arriving, **although every
sync succeeds**. This is the price of never losing a row. A naive watermark
would keep moving and skip this transaction's rows for good.

## Confirm

```sql
-- on SQL Server: who holds it, since when, doing what
select s.session_id, s.login_name, s.host_name, s.program_name,
       t.database_transaction_begin_time, r.command, r.wait_type, txt.text as last_sql
  from sys.dm_tran_database_transactions t
  join sys.dm_tran_session_transactions st on st.transaction_id = t.transaction_id
  join sys.dm_exec_sessions s on s.session_id = st.session_id
  left join sys.dm_exec_requests r on r.session_id = s.session_id
  outer apply sys.dm_exec_sql_text(
      (select most_recent_sql_handle from sys.dm_exec_connections c where c.session_id = s.session_id)) txt
 where t.database_id = db_id('pos') and t.database_transaction_begin_time is not null
 order by t.database_transaction_begin_time;
```

## Fix

- Find the owner (host, program). A till that crashed mid-sale, or a person
  running an update in a query window without committing, are the usual cases.
- Ask them to commit or roll back. If the session is abandoned, `KILL <session_id>`
  rolls it back. **This loses that transaction's changes**, so agree it with
  the store or the system owner first.
- Never "fix" it by moving the checkpoint forward. That is exactly how the
  rows get lost.

## Verify

`rdp_mssql_oldest_transaction_seconds` falls to 0, the POS backlog drains
within one or two syncs, and the next reconciliation is clean.
