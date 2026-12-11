# DeadlocksOnPOS

**Means:** more than five deadlocks on the POS SQL Server in ten minutes.

**Impact:** each deadlock rolls back one of the transactions involved. If the
till retries, the sale is delayed; if not, it fails at the counter. The
extractor is never a party to these: it reads under
`READ_COMMITTED_SNAPSHOT` and takes no shared locks.

## Confirm

The `system_health` Extended Events session records every deadlock graph:

```sql
select xed.value('@timestamp', 'datetime2') as at, xed.query('.') as graph
  from (select cast(target_data as xml) as t
          from sys.dm_xe_session_targets st
          join sys.dm_xe_sessions s on s.address = st.event_session_address
         where s.name = 'system_health' and st.target_name = 'ring_buffer') d
 cross apply t.nodes('//RingBufferTarget/event[@name="xml_deadlock_report"]') x(xed)
 order by at desc;
```

The graph names the two statements and the objects and locks they waited on.

## Fix

- Two code paths updating `sales` and `sale_lines` in opposite orders: make
  them take locks in the same order (header first, then lines).
- A missing index that turns a point update into a range scan: add it.
- A batch job (repricing, end-of-day) running during opening hours: move it,
  or make it work in small batches.

## Verify

`increase(rdp_mssql_deadlocks[10m])` falls back to 0.
