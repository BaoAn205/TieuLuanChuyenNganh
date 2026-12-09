"""Durable audit anchoring: Firestore owns the queue, not process memory."""
from datetime import datetime, timedelta, timezone
import logging


logger = logging.getLogger("uvicorn.error")


def process_batch(store, record, convert, hash_event, authenticate=None):
    current = datetime.now(timezone.utc)
    rows = store.pending_audit_events(current.isoformat(timespec="seconds"))
    if rows:
        logger.info("Audit anchor batch: %d due events; first event #%s", len(rows), rows[0]["event_id"])
    for row in rows:
        event_id = row["event_id"]
        # Do not anchor data that changed while waiting in the queue.
        try:
            event = convert(row)
            valid = hash_event(event) == row["data_hash"] and (authenticate is None or authenticate(row))
        except (KeyError, TypeError, ValueError):
            valid = False
        if not valid:
            logger.warning("Audit anchor rejected event #%s: invalid hash or signature", event_id)
            store.save_audit_event(event_id, {
                "blockchain_status": "failed", "anchor_error": "Audit hash/signature invalid before anchoring; admin review required",
            })
            continue
        event["submittedTxHash"] = row.get("anchor_submitted_tx_hash")
        try:
            result = record(event, on_submitted=lambda tx, event_id=event_id: store.save_audit_event(
                event_id, {"anchor_submitted_tx_hash": tx}
            ))
            if result is None:
                raise RuntimeError("Blockchain anchoring is disabled")
            store.save_audit_event(event_id, {
                "blockchain_status": "recorded", "blockchain_tx_hash": result["txHash"],
                "blockchain_block_number": result["blockNumber"],
                "blockchain_log_index": result["logIndex"], "anchor_error": None,
            })
            logger.info("Audit anchor confirmed event #%s in block %s", event_id, result["blockNumber"])
        except Exception as error:
            attempts = int(row.get("anchor_attempts", 0)) + 1
            logger.warning("Audit anchor retry scheduled for event #%s (attempt %d, %s)",
                           event_id, attempts, type(error).__name__)
            store.save_audit_event(event_id, {
                "anchor_attempts": attempts,
                "anchor_error": str(getattr(error, "detail", error))[:500],
                "anchor_due_at": (current + timedelta(seconds=min(3600, 60 * 2 ** min(attempts, 6)))).isoformat(timespec="seconds"),
            })
            # RPC/signer is unhealthy: avoid attempting the rest of the batch.
            break
