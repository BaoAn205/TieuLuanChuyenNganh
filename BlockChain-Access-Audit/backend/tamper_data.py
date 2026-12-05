"""Deliberately alter a Firestore audit record for the integrity demo."""

import argparse

from app.firestore_store import client
from app.main import event_data_hash, event_dict, legacy_event_data_hash


def main() -> None:
    parser = argparse.ArgumentParser(description="Alter one Firestore audit record for the tamper demo.")
    parser.add_argument("--event-id", type=int, required=True)
    parser.add_argument("--resource", default="/admin/secrets")
    parser.add_argument("--rehash", action="store_true", help="Also recompute the Firestore hash, to demonstrate that blockchain still detects tampering.")
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="Confirm deliberately modifying an audit record in Cloud Firestore.",
    )
    args = parser.parse_args()
    if not args.confirm:
        parser.error("This changes Firestore data. Add --confirm to continue.")

    reference = client().collection("audit_events").document(str(args.event_id))
    snapshot = reference.get()
    if not snapshot.exists:
        parser.error(f"Audit event #{args.event_id} was not found in Firestore.")
    row = snapshot.to_dict()
    row["resource"] = args.resource
    updates = {"resource": args.resource}
    if args.rehash:
        event = event_dict(row)
        updates["data_hash"] = (event_data_hash(event) if event["hashVersion"] >= 2 else
                                legacy_event_data_hash(event["userId"], event["action"], event["resource"], event["details"]))
    reference.update(updates)
    print(f"Changed resource for Firestore audit event #{args.event_id}; "
          f"its data_hash is {'recomputed' if args.rehash else 'unchanged'}. Blockchain evidence is unchanged.")


if __name__ == "__main__":
    main()
