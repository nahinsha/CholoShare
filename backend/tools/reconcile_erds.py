"""Build Stage 1 ERD reconciliation copies without modifying supplied PNGs."""

import base64
import html
import struct
import textwrap
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / '02_ERD_Diagrams'
OUTPUT = SOURCE / 'reconciled'

RECONCILIATIONS = {
    '00_Complete_Relationship_Overview.png': [
        'Pool context must show driver_id with id; pool UNIQUE (id, driver_id) supports FK10, FK14 and FK19.',
        'Show the Stage 1 composite target keys: vehicle (id, driver_id); ride_request (id, passenger_id);',
        'pool_membership (pool_id, ride_request_id); emergency_report (id, pool_id).',
        'All composite foreign keys use ON DELETE RESTRICT. Dashed nullable references keep their documented optionality.',
    ],
    '01_Accounts_Authentication.png': [
        'Section 22 identified no visual discrepancy for this diagram. Keep its original relationships and fields.',
        'Stage 1 implementation maps user_account to accounts.UserAccount (AbstractBaseUser), with phone login.',
        'The five other composite FK target keys are checked in their owning diagrams and the integrated PostgreSQL schema.',
    ],
    '02_Vehicles_And_Pools.png': [
        'Mark vehicle UNIQUE (id, driver_id); FK06 targets that exact pair from pool (vehicle_id, driver_id).',
        'Pool.driver_id is the vehicle owner through FK06; it is not a separate direct user_account foreign key.',
        'Keep vehicle.driver_id unique and mark ON DELETE RESTRICT for its user_account reference.',
    ],
    '03_Rides_And_Membership.png': [
        'Split paid_at (timestamp) from paid_by_driver_id (nullable bigint) in the pool_membership rows.',
        'Mark FK10 only on paid_by_driver_id as composite (pool_id, paid_by_driver_id) -> pool (id, driver_id).',
        'Mark UNIQUE (pool_id, ride_request_id) on pool_membership and UNIQUE (id, passenger_id) on ride_request.',
        'Separate/reposition FK08, FK09, FK10 and FK12 labels so each label identifies its own edge.',
    ],
    '04_Safety_Emergency.png': [
        'Split resolved_at from resolved_by_id; FK15 applies only to resolved_by_id and its Admin user reference.',
        'Mark emergency_report UNIQUE (id, pool_id), which is the FK16 target for emergency_report_ride.',
        'Show FK14 (pool_id, reported_by_id) -> pool (id, driver_id) and FK17 to pool_membership.',
        'Keep nullable resolution fields paired and all references ON DELETE RESTRICT.',
    ],
    '05_Complaints.png': [
        'Split decided_at from decided_by_id; FK21 applies only to decided_by_id and its Admin user reference.',
        'Show complaint.pool_id and the composite ownership references FK18, FK19 and FK20.',
        'Mark pool_membership UNIQUE (pool_id, ride_request_id) as FK18 target and ride_request UNIQUE (id, passenger_id) as FK20 target.',
        'Keep decided fields paired; a resolved complaint decision is terminal.',
    ],
    '06_Notifications_And_Governance.png': [
        'Add nullable typed admin_audit_log.complaint_id -> driver_complaint.id and emergency_report_id -> emergency_report.id.',
        'Both incident FKs use ON DELETE RESTRICT / Django PROTECT; audit rows remain permanent and append-only.',
        'Normal incident-based SENSITIVE_ACCESS requires exactly one typed reference and a non-empty reason.',
        'A pre-validation FAILED audit may have both references NULL; normal incident access requires exactly one non-NULL reference.',
        'Both references set is invalid. All other audit actions keep both references NULL.',
        'Keep non-sensitive audit actions free of incident references; do not use free-text incident_ref metadata.',
        'Retain FK27 (pool_id, ride_request_id) -> pool_membership (pool_id, ride_request_id).',
    ],
}


def png_size(path):
    with path.open('rb') as image:
        header = image.read(24)
    if header[:8] != b'\x89PNG\r\n\x1a\n':
        raise ValueError(f'Not a PNG: {path}')
    return struct.unpack('>II', header[16:24])


def render_copy(name, corrections):
    source = SOURCE / name
    width, height = png_size(source)
    wrapped = []
    for correction in corrections:
        wrapped.extend(textwrap.wrap(correction, width=max(70, width // 17), break_long_words=False))
    line_height = 27
    panel_height = 135 + len(wrapped) * line_height
    encoded = base64.b64encode(source.read_bytes()).decode('ascii')
    title = name.removesuffix('.png').replace('_', ' ')
    items = []
    y = 122
    for line in wrapped:
        items.append(f'<text x="48" y="{y}" class="body">{html.escape(line)}</text>')
        y += line_height
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg"
 width="{width}" height="{panel_height + height}" viewBox="0 0 {width} {panel_height + height}">
 <title>Stage 1 reconciled copy: {html.escape(title)}</title>
 <style>
  .panel {{ fill: #f5f8fb; }} .rule {{ stroke: #31516b; stroke-width: 3; }}
  .title {{ font: 700 34px Segoe UI, Arial, sans-serif; fill: #18354d; }}
  .subtitle {{ font: 20px Segoe UI, Arial, sans-serif; fill: #405b70; }}
  .body {{ font: 20px Segoe UI, Arial, sans-serif; fill: #20384b; }}
 </style>
 <rect width="100%" height="{panel_height}" class="panel"/>
 <text x="48" y="54" class="title">Stage 1 reconciliation — {html.escape(title)}</text>
 <text x="48" y="88" class="subtitle">Correction block controls the reconciled reading. Supplied PNG below is embedded unchanged.</text>
 <line x1="48" y1="101" x2="{width - 48}" y2="101" class="rule"/>
 {''.join(items)}
 <image x="0" y="{panel_height}" width="{width}" height="{height}"
   href="data:image/png;base64,{encoded}"/>
</svg>'''
    target = OUTPUT / f'{source.stem}_reconciled.svg'
    target.write_text(svg, encoding='utf-8')
    return target


def main():
    OUTPUT.mkdir(exist_ok=True)
    for source_name, corrections in RECONCILIATIONS.items():
        if not (SOURCE / source_name).is_file():
            raise FileNotFoundError(SOURCE / source_name)
        print(render_copy(source_name, corrections).relative_to(ROOT))


if __name__ == '__main__':
    main()
