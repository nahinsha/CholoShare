# CholoShare Stage 2 API Contract Rev2

**Status: REVIEW DRAFT — AWAITING OWNER APPROVAL**
**Implementation authorization: NOT GRANTED**
**Base document:** `CholoShare_03_Stage_2_API_Contract_Rev1.docx` (retained unchanged)
**Purpose:** Rev2 delta and finalization register for Rev1, plus repository crosswalk, B7 matrix, readiness findings, and change record.

## 1. Authority and review basis

Apply this hierarchy:

1. Product Requirements document, Revision 5 controlling closure addendum.
2. Stage 1 Database Architecture document, Revision 2 controlling closure addendum, read with its detailed Revision 3 schema specification where not superseded.
3. UI/UX Design Specification, including Section 22 corrections.
4. Figma Design Handoff Brief.
5. API Contract Rev1, review draft only.

The repository filenames differ from the earlier agent-ready names. The contents were checked: the Product Requirements file contains “REVISION 5 — FINAL DECISION CLOSURE”; the Stage 1 file contains “REVISION 2 — STAGE 1 DECISION CLOSURE”; Section 22 is in the available UI/UX specification. Rev1 correctly identifies itself as **REVIEW DRAFT — NOT APPROVED** and is subordinate to these sources.

This update reflects repository HEAD `6ce198cd8fc7d38aaeec4969503cf3e2420a9caa` (`Add B7 backend API and workflow tests`); the Stage 2 backend implementation commit `696bf5b` remains in its history. The implementation is committed, but this does not certify contract completeness or production readiness. The reported backend test-suite result is **105/105 PASS**. That aggregate result does not establish that every B7 matrix requirement, privacy/security control, provider behavior, or production gate has requirement-level verification. Rev1, the authority documents, application code, migrations, and database were not changed for this documentation update. No tests were run for this documentation update.

## 2. Rev2 status vocabulary

- **SOURCE-LOCKED:** directly required by a controlling authority or explicit owner-approved decision already recorded for this project.
- **SCHEMA-VERIFIED:** observed in the current models, migrations, and/or read-only PostgreSQL catalog inspection. This does not prove the business workflow exists.
- **PROPOSED:** a wire-level convention retained from Rev1 or used as an illustrative serialization; it does not create a business rule or owner decision. Serialization conventions are documented in Section 5.6.
- **OPEN — OWNER APPROVAL:** the authority set does not decide the behavior or wire contract.
- **NOT IMPLEMENTED:** no corresponding application API/service behavior exists in the repository.
- **UNVERIFIED:** direct evidence for a specific requirement is absent or not mapped; an aggregate suite pass alone does not change this status.

## 3. Contract baseline and source-locked decisions

### 3.1 Scope and paths

Rev1’s Phase 1 endpoint inventory and business scope remain the starting point. All endpoint paths are **relative to `/api/v1`**. For example, `POST /auth/register/` is mounted at `/api/v1/auth/register/`. Do not expose Phase 2 flexible matching, live GPS history, individualized ETA, Phase 2 driver snapshots, female-only pooling, or a public Admin-registration endpoint in this contract.

The public Admin-registration endpoint is prohibited. Public registration is Passenger or Driver only; Admin accounts are provisioned through the authorized administrative process.

### 3.2 Authentication, OTP, sessions and restricted access

The following behavior is source-locked or explicitly approved in the project decision history:

- Access JWT lifetime is 15 minutes and the browser keeps it in memory. Refresh JWT lifetime is 7 days, with rotation and revocation/blacklisting on logout and session invalidation. The application must validate the account `token_version` on every authenticated request.
- The refresh JWT is in an HttpOnly, Secure cookie, never in JSON or local storage. The approved deployment direction is same-origin/reverse-proxy, `SameSite=Lax`, a readable CSRF cookie plus `X-CSRFToken` on unsafe requests, strict Origin/Referer checks, and no wildcard credentialed CORS. Keep Rev1 refresh/logout paths and set refresh-cookie `Path=/api/v1/auth/` (relative route prefix `/auth/`). The cookie name is an implementation setting, not an API field; it is not fixed in this decision pass.
- OTP validity is 5 minutes; each challenge allows at most 5 wrong attempts; resend cooldown is 60 seconds per phone; fixed-window limits are 3 OTP requests per phone and 10 per IP per 15 minutes. A new challenge invalidates the prior active challenge. Windows start with the first counted request and reset at `window_start + 15 minutes`; increments are atomic.
- A single challenge/verification mechanism serves registration phone verification, phone change, gender change, and account restoration. `AUTH-02` returns an opaque operation handle with the same response shape whether or not an eligible unverified account/challenge exists. An eligible handle maps to exactly one challenge and purpose; an ineligible handle is a non-disclosing no-op and creates no `OtpChallenge`. `AUTH-03` verifies and consumes the challenge. For a successful `PHONE_VERIFICATION` challenge, it also issues a five-minute registration-scoped token. The token is sent as `Authorization: Bearer <registration_token>` only to `AUTH-09 POST /auth/registration/complete/`; it must be rejected by normal JWT authentication and every other API endpoint. `AUTH-09` verifies the token subject, challenge ID, challenge owner, purpose, consumed state, and expiry, then atomically applies phone verification. It issues the normal access token and refresh cookie only in the first successful completion response. A replay must not repeat state changes or issue another session. The existing `phone_verified_at` column supports an application-level conditional NULL-to-timestamp completion guard; the database does not independently enforce timestamp immutability. Do not add an unused-proof field or another database field. `PROF-02` performs phone-change eligibility validation only; `AUTH-02` remains the canonical challenge-creation endpoint. `PROF-03` applies phone change after verification and is not a second verifier. Purpose values are exactly `PHONE_VERIFICATION`, `PHONE_CHANGE`, `GENDER_CHANGE`, and `ACCOUNT_RESTORE`; Rev1's `REGISTRATION` value is invalid. Concurrent resend/verification must serialize against the current challenge and cannot make an older invalidated challenge valid again. The database partial unique constraint allows only one row per `(user, purpose)` with both `invalidated_at` and `consumed_at` NULL. It does not evaluate wall-clock expiry; an expired challenge must be treated as invalid and transitioned out of the active-row state before a replacement can be inserted. Challenge validity remains five minutes.
- Development/demo simulated OTP delivery must be clearly labeled and restricted to the development-only sink. Never return OTPs in production API responses or write them to production logs. Simulated OTP must not be accepted in production.
- A suspended or `DELETION_PENDING` account receives only the actions authorized by the Master Requirements' scope-limited login and A8. A `DELETION_PENDING` Driver with an unresolved own STARTED/INTERRUPTED pool may complete a STARTED ride, resume a ride, propose completion, or report an emergency, and may restore the account. A Passenger may resolve only their own qualifying ride; may cancel their own INTERRUPTED ride, confirm an eligible completion proposal, or change payment method only for their own ride in that resolving pool and only until it is PAID. A restricted Driver may mark PAID only for a COMPLETED ride in the same pool that was already part of that Driver’s own STARTED/INTERRUPTED trip when restriction began. A `DELETION_PENDING` account may restore using password, phone OTP, and explicit confirmation. Restoration clears `DELETION_PENDING` but never clears suspension. No unrelated account or business actions are permitted.
- **Mode precedence:** `FULL` applies only while account status is ACTIVE and the account is not suspended. `TRIP_RESOLUTION` applies only while an eligible own STARTED/INTERRUPTED trip/pool exists; it is restricted to that trip's authorized actions above. `RESTORE_ONLY` applies after deletion-pending status when no qualifying trip remains (or after the trip resolves); it permits own restore plus authentication/session maintenance only. A deletion-pending user with a still-resolving trip has the source-authorized trip-resolution actions plus restore; this is an explicit source exception, not an expansion to other business actions. If the account is also suspended, restoration leaves it suspended and the account must remain restricted. Refresh must re-read account status, suspension, trip ownership/state, and allowed action on every request; it cannot widen the mode. Logout is always permitted and revokes the current refresh session. If the client cannot prove current eligibility, deny the action. Notifications are not part of any restricted mode.
- Restricted-session visibility is limited to the account’s own qualifying ride and the data needed to resolve it. Notifications are not part of the restricted permission set. Ordinary personal-data privacy rules continue to apply.

**OTP implementation boundary:** The owner-selected operation-handle and verifier-only flow is recorded above and in §7. The handle is an API opaque value, not a public database ID; its eligible mapping must bind the exact challenge and purpose and expire no later than that challenge. Ineligible requests must not create placeholder/orphan `OtpChallenge` rows. Verification failure must not reveal whether the submitted phone/account exists. For registration, only `AUTH-09` accepts the registration-scoped bearer token; all other routes use their normal authentication rules. The token's challenge ID and subject must match the consumed `PHONE_VERIFICATION` challenge and its owner, and its five-minute expiry must be checked. The completion transaction applies the NULL-to-timestamp `phone_verified_at` transition once; only the request that wins that transition may receive a normal session. A replay returns the current safe completion result without a normal session. `OtpChallenge.consumed_at` records OTP consumption; `UserAccount.phone_verified_at` records registration completion, so no additional schema field is required for this replay guard. The authority does not define an OTP digit count; Rev1's `six-digit-code` example is unsupported.

### 3.3 Fare and payment

The fare basis is **3000 poisha base + 1500 poisha per kilometre**. Each member’s pool discount is 20% when the pool has at least two active passengers; the locked Stage 1 schema specifies integer-poisha values and floor discount arithmetic. Fare is fixed at ACCEPTED and payment is offline only. A Driver may mark PAID only for a COMPLETED ride in that Driver’s own pool. Payment status is final after PAID. Payment-method changes are permitted only while UNPAID; the D5 database trigger enforces this.

The controlling examples are resolved by the source values:

| Distance | Undiscounted fare | 20% discount | Fare due |
|---:|---:|---:|---:|
| 2 km | 6000 poisha | 1200 poisha | **4800 poisha** |
| 4 km | 9000 poisha | 1800 poisha | **7200 poisha** |

These are formula acceptance values, not evidence of an implemented API fare calculator. Golden tests must use the source example inputs and verify the integer-poisha outputs. If production distance is not an exact kilometre multiple, the service must use the approved Stage 1 integer distance representation and formula; do not introduce floating-point currency or a different rounding rule.

### 3.4 Emergency, complaints, notifications, Admin and privacy

- **Emergency completion proposals:** retain multiple historical proposals per ride and every action; enforce at most one PENDING proposal per ride. The allowed statuses are `PENDING`, `CONFIRMED`, `WITHDRAWN`, `SYSTEM_CLOSED`; action types are `PROPOSED`, `PASSENGER_CONFIRMED`, `DRIVER_WITHDREW`, `SYSTEM_CLOSED`. The proposal belongs to its specific interrupted ride/pool membership. The Driver may withdraw while valid; only the Passenger confirms. Automatically close a pending proposal atomically when the ride leaves `INTERRUPTED`; record system actor and `RIDE_STATE_CHANGED`. No expiry or new notification type is added. Expose pending status only to the authorized ride participants.
- **Complaints:** transitions are `OPEN -> UNDER_REVIEW` or `RESOLVED`, and `UNDER_REVIEW -> RESOLVED`; direct `OPEN -> RESOLVED` is permitted; `RESOLVED` is terminal. Duplicate decisions are rejected. `decision_note` and `internal_notes` are Admin-only. `admin_message` is a separate Driver-visible field, required only for `WARNING`, shown only with that warning. Driver never sees complainant identity or description. No separate review-start audit action is added.
- **Complaint evidence lifecycle:** preserve evidence while unresolved. After resolution, apply the approved post-resolution evidence-retention/deletion policy; no retention duration is added here. Rev5 requires redacting direct identifiers where practicable during eligible account purge without changing the factual incident record. Do not add database append-only protection for `ComplaintNote`; retain Stage 1 append-only protection for `AdminAuditLog` and `RideStatusHistory`. `ComplaintNote` is Admin-only; the approved project decision leaves `internal_notes` unused for now. A note API must not expose notes to Drivers or Passengers.
- **Notifications:** the five approved types are `DRIVER_NEW_PASSENGER`, `TRIP_INTERRUPTED`, `PHONE_CHANGED`, `DRIVER_POOL_ASSIGNED`, and `PASSENGER_DRIVER_UNAVAILABLE`. Recipients, references, and transaction timing follow Master A1 and Stage 1 B1. Notification creation follows membership creation in the same transaction; rollback removes it and other sessions see it only after commit. Notifications are in-app only, contain no restricted personal data, and are retained 30 days. Under selected OD-8, the recipient may list their own notifications and mark one recipient-owned notification read through `NOTIF-02`; there is no read-all or unread-count operation. Restricted sessions have no notification access.
- **Admin ordinary views:** expose only operational information required for the relevant action. The selected ordinary projection includes names of directly involved ride/pool participants, vehicle, ride/pool status, seats, zone, fare/payment and status history. It excludes phone, gender, exact GPS coordinates/addresses and unrelated personal data. Admin emergency detail includes `EmergencyReport.description`; the emergency queue does not. Passenger responses never include the emergency description. Sensitive access is separate: one directly involved target user, one typed incident reference (`complaint_id` XOR `emergency_report_id`), a non-empty reason, least-privilege requested fields (`phone` or `gender` individually), and audit in the same transaction before disclosure. Never return GPS, passwords, OTPs, tokens, or unrelated account data. Failed audit means no disclosure. Authenticated Admin denied/failed attempts are audit-recorded as required by the approved security behavior.
- **Audit fields/enums:** use the existing `AdminAuditLog.Action` values `RIDE_CANCEL`, `POOL_FORCE_UNASSIGN`, `VEHICLE_SUSPEND`, `VEHICLE_REACTIVATE`, `USER_SUSPEND`, `USER_REACTIVATE`, `EMERGENCY_RESOLVE`, `COMPLAINT_DECISION`, `SENSITIVE_ACCESS`; use target types `RIDE_REQUEST`, `POOL`, `VEHICLE`, `USER`, `EMERGENCY_REPORT`, `DRIVER_COMPLAINT`. `reason` is mandatory/nonblank in the schema. Do not put unnecessary personal data, credentials, OTPs, tokens, or full request bodies in `reason` or `metadata`; do not use a free-text incident reference. A normal incident-based sensitive access has exactly one typed FK. A pre-validation `FAILED` audit may have both typed refs NULL; the Stage 1 check permits that only for `metadata.outcome=FAILED`. A `DENIED` audit after the incident is identified must carry exactly one typed FK. Both refs set is invalid. Other audit actions have both refs NULL.
- **Location completion signal:** if no approved fresh location sample exists, set/use `LOCATION_UNVERIFIED`; completion is never blocked by the flag. The one-time Driver online coordinate is discarded after online-eligibility validation and is never completion evidence. Stage 1 has no qualifying fresh sample source, so this is the source-resolved Phase 1 behavior; no alternative source or feature is implied.
- **Coordinates:** exact pickup/destination coordinates and addresses are removed from ordinary API responses immediately at terminal ride status. The existing cleanup job clears them within 24 hours after trip end, except only exact evidence necessary for an unresolved complaint/emergency. An evidence hold never grants ordinary API visibility.
- **Field visibility:** Passenger sees their own fare breakdown; no passenger sees another Passenger's fare/payment. An assigned Driver sees each Passenger's name, seats, pickup, destination, final fare and payment status, but never gender or discount breakdown. A co-passenger sees another active member's name and seat count only. Passenger phone is shown only to that ride's assigned Driver when `share_phone=true`, and only in `ACCEPTED`, `DRIVER_ARRIVED`, `STARTED`, or `INTERRUPTED`; Driver phone is shown to the Passenger(s) of that ride in those states. No phone is exposed after terminal status and no phone is shared between Passengers. Passenger sees the assigned Driver's name, vehicle name/type/capacity, and their own seats. Admin ordinary views hide phone/gender and exact trip locations. After a pool ends, history shows only the Passenger's own data, not former co-passenger names. These are Master §9 rules, omitted from Rev2's initial summary and now included here.

## 4. Global wire conventions: owner-selected conventions

These are owner-selected API conventions for Rev2, not new business requirements. Preserve all source-defined 401 authentication, 403 authorization, 404 ownership-hiding, and 409 state-conflict semantics. Never expose stack traces, SQL/provider details, credentials, OTPs, tokens, internal authorization reasons, or another user's protected resource existence.

### Success and error envelopes

For JSON responses with a body, success uses:

```json
{"data": {}, "meta": {}}
```

For list responses, `data` is the result array and `meta.next_cursor` is the next opaque cursor or `null` when there is no next page. A successful action returns its resulting representation in `data`. `AUTH-06` logout is `204 No Content` and has no response body.

Errors use the sanitized envelope:

```json
{"error": {"code": "ERROR_CODE", "message": "Safe message", "fields": {}, "request_id": "..."}}
```

The selected status mapping is: GET success `200`; successful create `201`; successful action `200`; validation `400`; rate limit `429`; temporary provider outage `503`; invalid/malformed upstream response `502`; safe unexpected or audit failure `500`; preserve source-defined `401`, `403`, `404`, and `409`. Do not return upstream bodies or secrets in the error fields. A same-actor retry of an already-applied action returns `200` with the current result and does not repeat side effects; a competing state transition remains `409` where source rules require conflict.

### Identifiers, timestamps and collections

All JSON primary-key values are decimal strings to preserve bigint values in JavaScript. URL path identifiers remain positive decimal path segments. Timestamps serialize as UTC RFC 3339 with `Z`. Use cursor pagination, with stable ordering `(created_at DESC, id DESC)` where those fields exist. Cursor contents are opaque to clients; filters remain allow-listed and cannot override ownership. No numeric page-size bound is introduced by this decision. If a collection lacks `created_at`, its endpoint-specific stable cursor key remains to be documented from the existing model before implementation; do not add schema fields merely for pagination.

### Refresh cookie

Keep the Rev1 refresh/logout route paths and set the refresh cookie `Path=/api/v1/auth/`. It remains Secure, HttpOnly, SameSite=Lax and CSRF-protected. The browser sends it to other `/auth/` routes; handlers other than refresh/logout ignore it. Cookie name remains an implementation setting and is not part of the JSON API contract.

### Phase 1 location endpoints

`LOC-01` search, `LOC-02` reverse-geocode and `LOC-03` route preview require an authenticated Passenger or Driver. Route preview returns distance plus GeoJSON geometry only; it remains informational and cannot affect fare or matching. A temporary provider outage maps to `503`; malformed or invalid upstream response maps to `502`. When a valid reverse-geocode response contains no usable address, preserve the submitted coordinates and return a blank address; transport outages and invalid upstream responses retain the selected `503`/`502` mappings. Provider attribution, explicit-submit behavior, normalized-query 24-hour cache, provider terms and rate limiting remain unchanged; no numeric provider limit or route duration is added.

### Driver assignment and notifications

While the Driver is online and in FULL mode, the client polls `/pools/assigned/` and the notification list. OD-6 selects polling; 15 seconds is a proposed implementation interval, not a source-defined business rule. It does not change or extend the server's five-minute acceptance deadline or add a notification type. Stop polling when the Driver is offline or the session is no longer FULL.

### Repeated actions

For an identical action repeated by the same actor after it has already succeeded, return `200` and the current resulting representation without repeating notifications, audit entries, membership changes, or other side effects. This does not convert competing or invalid state transitions into success and does not require a generic `Idempotency-Key`.

All paths in the route inventory remain relative to `/api/v1`.

## 5. Rev1 endpoint inventory carried into Rev2

The endpoint inventory starts from Rev1 and identifies retained Rev1 routes, the intentionally omitted SAFE-06 action, and the owner-approved AUTH-09 and COMP-NOTE additions. Do not add public candidate-pool discovery, public Admin registration, or Phase 2 endpoints.

| Domain | Rev1 endpoint IDs and relative paths |
|---|---|
| Auth | `AUTH-01 POST /auth/register/`; `AUTH-02 POST /auth/otp/request/`; `AUTH-03 POST /auth/otp/verify/`; `AUTH-04 POST /auth/login/`; `AUTH-05 POST /auth/refresh/`; `AUTH-06 POST /auth/logout/`; `AUTH-07 GET /auth/me/`; `AUTH-09 POST /auth/registration/complete/` (owner-approved addition; registration-token completion). `AUTH-08` is Admin provisioning, not a public endpoint. |
| Account/profile | `ACC-01 POST /account/deletion-request/`; `ACC-02 POST /account/restore/`; `ACC-03 GET /account/lifecycle/`; `PROF-01 PATCH /profile/`; `PROF-02 POST /profile/phone-change/`; `PROF-03 POST /profile/phone-change/confirm/` (applies phone change after canonical verification; not an OTP verifier); `PROF-04 POST /profile/gender-change/`. |
| Vehicle/availability | `VEH-01 POST /vehicles/`; `VEH-02 GET /vehicles/me/`; `VEH-03 PATCH /vehicles/me/`; `DRV-01 POST /driver/availability/online/`; `DRV-02 POST /driver/availability/offline/`. |
| Phase 1 locations | `LOC-01 GET /locations/search/`; `LOC-02 GET /locations/reverse-geocode/`; `LOC-03 POST /locations/route-preview/`. Search is explicit-submit through the backend provider adapter; no keystroke autocomplete. |
| Rides/pools | `RIDE-01 POST /rides/`; `RIDE-02 GET /rides/`; `RIDE-03 GET /rides/{ride_id}/`; `RIDE-04 POST /rides/{ride_id}/cancel/`; `RIDE-05 PATCH /rides/{ride_id}/payment-method/`; `POOL-01 GET /pools/assigned/`; `POOL-02 GET /pools/{pool_id}/`; `POOL-03 POST /pools/{pool_id}/accept/`; `POOL-04 POST /pools/{pool_id}/reject/`; `POOL-05 POST /pools/{pool_id}/unassign/`; `POOL-06 GET /pools/{pool_id}/members/`. |
| Ride actions/payment | `RIDE-06 POST /rides/{ride_id}/arrive/`; `RIDE-07 POST /rides/{ride_id}/start/`; `RIDE-08 POST /rides/{ride_id}/complete/`; `RIDE-09 POST /rides/{ride_id}/mark-paid/`; `PAY-01 GET /rides/{ride_id}/fare/`; `PAY-02 GET /driver/income-summary/`. |
| Safety/complaints | `SAFE-01 POST /emergencies/`; `SAFE-02 GET /emergencies/{report_id}/`; `SAFE-03 POST /emergencies/{report_id}/resolve/`; `SAFE-04 POST /emergencies/{report_id}/completion-proposals/`; `SAFE-05 POST /emergency-completion-proposals/{proposal_id}/confirm/`; `COMP-01 POST /complaints/`; `COMP-02 GET /complaints/mine/`; `COMP-03 GET /driver/complaint-notices/`; `COMP-04 POST /admin/complaints/{complaint_id}/review/`; `COMP-05 POST /admin/complaints/{complaint_id}/decision/`; `COMP-NOTE POST /admin/complaints/{complaint_id}/notes/` (owner-selected, create-only, unresolved complaints). Rev1’s Passenger `SAFE-06 reject` endpoint is omitted because its action is absent from the approved proposal vocabulary; no replacement action is proposed. |
| Notifications | `NOTIF-01 GET /notifications/`; `NOTIF-02 POST /notifications/{notification_id}/read/`. Access is to the recipient’s own notifications under a normal FULL session only. No notification endpoint is permitted under `TRIP_RESOLUTION` or `RESTORE_ONLY`. |
| Admin/governance | `ADMIN-01 GET /admin/users/`; `ADMIN-02 POST /admin/users/{user_id}/suspend/`; `ADMIN-03 POST /admin/users/{user_id}/reactivate/`; `ADMIN-04 POST /admin/vehicles/{vehicle_id}/suspend/`; `ADMIN-05 POST /admin/vehicles/{vehicle_id}/reactivate/`; `ADMIN-06 POST /admin/pools/{pool_id}/force-unassign/`; `ADMIN-07 POST /admin/rides/{ride_id}/cancel/`; `ADMIN-08 GET /admin/emergencies/`; `ADMIN-09 POST /admin/emergencies/{report_id}/resolve/`; `ADMIN-10 GET /admin/audit-logs/`; `ADMIN-SENS-01 POST /admin/sensitive-access/`. Each Admin action remains role-checked, reason-checked where required, transactional with its audit entry, and constrained by the source lifecycle. |

Rev1’s `SAFE-06` is the only route-level contradiction found against the approved proposal action vocabulary. Its removal is supported by the approved action set; do not substitute a new Passenger rejection action. Any additional full request/response schema for an endpoint remains subject to §7 when the authority only gives behavior, not wire fields.

### 5.1 Endpoint-by-endpoint definition audit

Rev1 examples are inherited candidates, not exact schemas. Apply the OD-1 through OD-10 selections in Section 18; any endpoint fields the sources and those selections do not fix are identified as PROPOSED WIRE and listed in Section 5.6. Do not treat a candidate shape as approved.

| Endpoint(s) | Audit result and exact correction needed |
|---|---|
| `AUTH-01` | Required registration fields and public ADMIN rejection match Master §3. The proposed flow creates the account with `phone_verified_at=NULL`; challenge creation then uses `AUTH-02`. No normal session is issued before successful `AUTH-09`. The opaque operation-handle flow and enumeration-safe `AUTH-02` response apply. |
| `AUTH-02` | Request purpose must use schema enum `PHONE_VERIFICATION`, not Rev1 `REGISTRATION`; OTP response must not contain the OTP. Return the same `{data:{operation_handle},meta:{}}` shape for eligible and ineligible requests; an ineligible handle is a non-disclosing no-op and creates no `OtpChallenge`. This remains the canonical challenge-creation endpoint for every purpose. |
| `AUTH-03` | Accept the opaque `operation_handle` and OTP code; it resolves to the exact challenge for eligible requests. Verify and consume atomically. For successful `PHONE_VERIFICATION`, issue a five-minute registration-scoped token; use `Authorization: Bearer <registration_token>` only on `AUTH-09`, and reject it in normal JWT authentication and every other endpoint. Return the consumed challenge ID with the token. Other purposes retain the verifier-only follow-up command. A no-op handle does not reveal account/phone existence. Rev1's six-digit OTP shape has no source authority; do not impose a digit count. This is the only OTP verification route. |
| `AUTH-04` | Uniform public failure for unknown phone, wrong password, and blocked/ineligible account is locked. OD-1 fixes validation/rate-limit status conventions; success fields and account projection remain candidate wire details in Section 5.6. |
| `AUTH-05`, `AUTH-06` | OD-3 selects the existing Rev1 paths and refresh-cookie Path `/api/v1/auth/`; Secure/HttpOnly/SameSite=Lax, rotation, revocation, CSRF and current-account checks remain required. Cookie name is an implementation setting. |
| `AUTH-07` | Self-only account summary. Do not return gender or unrelated private data by default; access scope is source-locked, while the exact response projection remains a candidate wire detail in Section 5.6. |
| `ACC-01` | Rev1 response omits `grace_started_at`. It must equal the actual timestamp grace begins: after Passenger STARTED/INTERRUPTED rides resolve, or after Driver has no non-terminal pool. `restore_deadline` derives from that timestamp plus the original 15-day window; deferral/suspension does not extend it. At request time, Passenger pre-start rides are cancelled atomically; Driver eligible pools unassign atomically. |
| `ACC-02`, `ACC-03` | Restore requires password, phone OTP and explicit confirmation; restore never clears suspension. `AUTH-03` verifies the purpose-bound challenge and the domain command applies it. Lifecycle/read responses are self-only and constrained by source-locked restricted-session rules; remaining body/session/projection details are listed in Section 5.6. |
| `PROF-01` | Name-only update is source-backed; role, phone, gender, status and suspension are not mass-assignable. |
| `PROF-02`, `PROF-03` | `PROF-02` performs phone-change eligibility validation using the current password and proposed new number; it does not create an OTP challenge. `AUTH-02` is the canonical challenge-creation endpoint for `PHONE_CHANGE`; `AUTH-03` verifies and consumes it; `PROF-03` applies the phone change using the consumed owner-bound challenge ID. Do not duplicate challenge creation or OTP verification. Target phone remains unchanged until `PROF-03` succeeds. |
| `PROF-04` | Passenger-only; current password, new FEMALE/MALE value, phone OTP, 30-day cooldown and no active ride. `AUTH-03` verifies only; `PROF-04` applies the gender change using the consumed owner-bound challenge ID; no driver gender-change route. |
| `VEH-01`–`VEH-03` | Business rules/capacity limits match Master §4. Rev1 wire aliases `name`/`passenger_capacity` must map to model `model_name`/`capacity` or be changed; JSON naming is not source-locked. Vehicle edits cannot alter existing pool snapshots. |
| `DRV-01` | Rev1 request `{}` is wrong for the already approved one-time location gate. Request must carry latitude/longitude; reject missing/out-of-range coordinates, use only for Online eligibility, discard after validation. No claim of browser permission or authenticity verification. |
| `DRV-02` | Driver offline is rejected with ACCEPTED/DRIVER_ARRIVED/STARTED/INTERRUPTED work; an OPEN pool is standard-unassigned with the required offline reason. OD-10 same-actor replay is 200/current result without repeated effects. |
| `LOC-01`–`LOC-03` | Authenticated Passenger/Driver access; explicit Nominatim submit/cache; coordinate-primary fallback; and informational route preview with distance plus GeoJSON geometry are selected under OD-5 and remain source-compatible. Temporary outage is 503; invalid/upstream response is 502; valid reverse-geocode result without an address preserves coordinates and returns blank address. 750m snap, attribution/provider terms and rate limiting remain source-locked; no numeric rate limit or route duration is added. |
| `RIDE-01` | Passenger/verified/ACTIVE eligibility, one active ride, server-derived zone/distance/fare, and immutable fields are locked. Do not accept client zone/fare/status/driver/pool. Rev1's 4800-poisha sample with zero discount is inconsistent: 2 km fare is 6000 undiscounted; 4800 requires the 20% pool discount. |
| `RIDE-02`, `RIDE-03` | Apply Master §9 ownership and field visibility exactly; no arbitrary `passenger_id` filter. Return only own historical ride after pool end. Suppress exact coordinates/addresses immediately at terminal status. Rev1 response samples are incomplete to certify field-by-field privacy. |
| `RIDE-04` | Passenger cancellation reason is optional; omission uses the source-required default history reason. Membership/seat effects occur once; rematching follows commit. OD-10 same-actor replay is 200/current result without repeated effects. |
| `RIDE-05` | Payment method maps to `RideRequest.payment_method`; D5 permits while related membership is UNPAID and rejects after PAID. Apply A8 only in the same qualifying resolving pool. |
| `POOL-01`, `POOL-02`, `POOL-06` | Driver/active-member ownership only; use Master §9 role-specific fields and ownership-hidden 404. Admin ordinary pool projection excludes phone/gender/exact location. Use selected decimal-string IDs and cursor pagination/order from §4. |
| `POOL-03`-`POOL-05` | Driver ownership, five-minute accept deadline, approved transitions, lock order and unassignment/exclusion rules apply. OD-1/OD-10 fix status and replay conventions; only endpoint-specific request/reason or response fields remain candidate wire details. |
| `RIDE-06`, `RIDE-07` | Driver must own the assigned ride/pool; enforce source-defined state transitions and no late join after DRIVER_ARRIVED. OD-1/OD-10 fix status and replay conventions; remaining projection fields are candidate wire details. |
| `RIDE-08` | Completion is per ride and never blocked by location flag. With no approved fresh sample source in Stage 1, use `LOCATION_UNVERIFIED`; the one-time Online location is not evidence and no new request field/source is assumed. |
| `RIDE-09`, `PAY-01` | Payment state/fare snapshots are on `PoolMembership`, not `RideRequest`. `paid_by_driver_id` must be the pool's actual Driver; PAID only for that Driver's own COMPLETED ride. Driver sees final fare/payment only; Passenger sees own breakdown; co-passenger sees none. |
| `PAY-02` | Master §8 and UI/UX explicitly require only backend-calculated collected and pending amounts grouped by CASH/BKASH/NAGAD. Remove Rev1 `from`/`to` filters and any count/KPI/ledger fields. The exact JSON container names are a wire convention, not a business decision. |
| `SAFE-01`-`SAFE-03` | Driver reports from STARTED; linked active rides become INTERRUPTED atomically; Passenger sees category/status but not description; Driver resumes an individual linked INTERRUPTED ride; Admin later resolves the report. |
| `SAFE-04`, `SAFE-05` | Remove Rev1 `proposal_reason`: no proposal reason field exists in the model or approved lifecycle. Proposal is tied to the specific interrupted ride; one pending; only Passenger confirms; Driver withdrawal is not Passenger rejection; system closure is `RIDE_STATE_CHANGED`; preserve actions. |
| `COMP-01` | Rev1 request omits required `category`; add the approved category. Derive the Driver from ride membership history, enforce 7-day eligibility and unique ride/driver. Passenger-authored description remains private evidence. |
| `COMP-02`, `COMP-03` | Passenger reads own safe complaint state; Driver receives only category + `admin_message` after WARNING, never complainant identity/description/notes. |
| `COMP-04` | OPEN→UNDER_REVIEW is allowed, but there is no separate review-start audit action. Rev1's mandatory `reason` is unsupported for this transition as written; keep request/action audit semantics explicit and do not write a fabricated audit enum. |
| `COMP-05` | Rev1 omits required `decision_note` and conflates audit `reason` with complaint decision content. Keep `decision_note` and `AdminAuditLog.reason` separate. SUSPEND also writes USER_SUSPEND in the same transaction; WARNING requires `admin_message`; no Driver visibility of notes. |
| `NOTIF-01`, `NOTIF-02` | Recipient-only and approved five types; own inbox only. `NOTIF-02` marks one recipient-owned notification read, using `read_at`; no read-all or unread-count endpoint. A repeated mark-read returns the current representation without duplicate effects. No access in TRIP_RESOLUTION/RESTORE_ONLY. |
| `ADMIN-01` | Admin-only read-only projection uses directly involved participant names, vehicle, ride/pool status, seats, zone, fare/payment and status history; phone/gender/exact GPS and unrelated personal information are excluded. Pagination follows §4. |
| `ADMIN-02`, `ADMIN-03` | Use USER_SUSPEND/USER_REACTIVATE and mandatory reason. Passenger suspension cancels eligible pre-start rides atomically; Driver suspension unassigns eligible pools; STARTED/INTERRUPTED continue. Reactivation does not restore deletion-pending status or cancelled work. |
| `ADMIN-04`, `ADMIN-05` | Use VEHICLE_SUSPEND/VEHICLE_REACTIVATE, mandatory reason, approved pool effects; reactivation does not bring Driver online or trigger matching. |
| `ADMIN-06`, `ADMIN-07` | Use POOL_FORCE_UNASSIGN / RIDE_CANCEL and mandatory reason; only source-authorized states; no completed ride changes; status/history/audit transaction must be atomic. |
| `ADMIN-08`, `ADMIN-09` | Emergency queue contains operational metadata without `description`; Admin emergency detail includes `EmergencyReport.description`. Passenger responses never include it. Admin resolves the report; no real-time assignment, ride completion, or invented transition. `EmergencyReport` has `resolved_at/resolved_by`, not a stored status field; API `status` is derived. |
| `ADMIN-10` | Read-only audit projection; never expose secrets/full payloads; exact filters/fields remain candidate wire details in Section 5.6. Audit table remains append-only/permanent. |
| `ADMIN-SENS-01` | One directly involved target user, exactly one incident FK, non-empty reason, and one approved field (`phone` or `gender`) per request. Complaint target set: complainant or complaint Driver. Emergency target set: reporter, pool Driver, or Passenger on a ride linked through `EmergencyReportRide`. Audit before disclosure; only pre-validation FAILED attempts may have both typed refs NULL, not a DENIED request after an incident has been identified. No GPS/password/OTP/token/unrelated data. JSON uses selected conventions in §4. |

This endpoint audit applies the selected OD-1 through OD-10 conventions alongside source-locked rules. Proposed serialization and the wire-level contract serialization are described in Section 5.6; Rev2 remains REVIEW DRAFT — AWAITING OWNER APPROVAL.

### 5.2 Contracts that can be fixed from existing authority

The following request/response semantics can be made explicit without adding business rules. Common envelope, ID, timestamp and pagination conventions follow the selected OD-1/OD-2 choices in §4. Endpoint-specific field names remain proposals only where neither an authority nor the owner decisions define them.

**`AUTH-02 POST /auth/otp/request/` and `AUTH-03 POST /auth/otp/verify/`**

`AUTH-02` remains the only challenge-creation route. Its response shape is identical for eligible and ineligible public requests:

```json
{"data":{"operation_handle":"<opaque-handle>"},"meta":{}}
```

The eligible handle binds to one exact `OtpChallenge`, purpose and owner, and is not its public database ID. The ineligible handle is a no-op; it creates no challenge row. Handle validity may not outlast the linked challenge's existing five-minute expiry. Never return an OTP. `AUTH-03` request fields are `operation_handle` and `code`; it verifies and consumes the exact challenge. For `PHONE_VERIFICATION`, successful verification also returns the decimal-string `challenge_id` and issues a five-minute registration-scoped token. Its transport is `Authorization: Bearer <registration_token>`. The token subject identifies the challenge owner and its claims bind the consumed challenge ID and `PHONE_VERIFICATION` purpose. It is accepted only by `AUTH-09`; normal JWT authentication and every other endpoint reject it. For other purposes, `AUTH-03` returns the consumed challenge ID for the existing domain command. Invalid, expired, wrong-code and no-op-handle failures use the same sanitized failure shape and do not disclose whether the phone/account exists. Do not impose an OTP digit count.

**`AUTH-09 POST /auth/registration/complete/` (owner-approved route)** accepts the consumed challenge ID and registration-scoped bearer token. It validates token subject, challenge ID, owner, purpose, consumed state, and expiry, then atomically updates `phone_verified_at` with a NULL precondition. The existing column supports an application-level one-time replay guard: only the request that wins this conditional state transition may receive a normal access token and refresh cookie. A replay returns the current safe completion result without repeating state changes or issuing another session. `OtpChallenge.consumed_at` records OTP consumption, while `UserAccount.phone_verified_at` records completion; no new schema field is required. The database does not independently enforce that this timestamp is immutable; the endpoint transaction must enforce the conditional transition. The normal session is issued only after successful completion. See §5.3 for examples.

For phone change, `PROF-02` validates eligibility only; `AUTH-02` creates the `PHONE_CHANGE` challenge, `AUTH-03` verifies it, and `PROF-03` applies it using the consumed owner-bound challenge ID. `PROF-03` reads the proposed number from that challenge's existing `OtpChallenge.target_phone`; it does not accept or re-verify a second phone value. `PROF-02` and `PROF-03` do not create or verify challenges. `PROF-04` applies the source-required requested gender through the authenticated domain command with the consumed `GENDER_CHANGE` challenge ID; `ACC-02` similarly applies restoration after canonical verification.

**`DRV-01 POST /driver/availability/online/`**

Required request information: one `latitude` and one `longitude`, numeric and within latitude `[-90, 90]` and longitude `[-180, 180]`. Reject either missing/invalid coordinate. Browser permission is gated by the client before the action. The server does not claim it verified browser permission or coordinate authenticity. The sample is used only for eligibility and discarded; it is not saved or used later for completion. Response reports the resulting Online state and does not echo the sample.

**`RIDE-08 POST /rides/{ride_id}/complete/`**

Completion remains per ride and is never blocked by a location flag. There is no qualifying fresh driver-location field/model in Stage 1, so the Phase 1 result is `completion_flag_code: "LOCATION_UNVERIFIED"`. Do not add a location request field or reuse the Online sample. The response may include the resulting ride status and flag; terminal coordinate/address fields must be absent immediately.

**`COMP-01 POST /complaints/`**

Required request semantics: own `ride_id`, a source-approved `category`, and optional complaint `description`. The Driver is derived from membership history, never chosen by the Passenger. Enforce the seven-day eligibility and one complaint per ride/Driver. Success creates `OPEN`; the Passenger sees only their own safe complaint record. Driver disclosure remains limited to category and `admin_message` after WARNING.

**`COMP-05 POST /admin/complaints/{complaint_id}/decision/`**

Required decision semantics: one of `WARNING`, `SUSPEND`, or `NO_ACTION`; mandatory nonblank Admin audit `reason`; `decision_note` stored separately; `admin_message` required only for WARNING and omitted for other decisions. SUSPEND writes the complaint decision and USER_SUSPEND audit/action in one transaction. `internal_notes` remains unused. Audit failure rolls back the decision. JSON key names/status are proposals under OD-1.

**`PAY-02 GET /driver/income-summary/`**

No date filter is source-authorized. The only summary is the current Driver's backend-calculated collected and pending amounts by `CASH`, `BKASH`, and `NAGAD`; no payout, commission, wallet, ledger, forecast, ride count, or performance KPI. A representative semantic payload is:

```json
{
  "collected_poisha": {"CASH": 0, "BKASH": 0, "NAGAD": 0},
  "pending_poisha": {"CASH": 0, "BKASH": 0, "NAGAD": 0}
}
```

This object shape is a proposed serialization of the source-defined totals, not an additional business decision.

**`NOTIF-02 POST /notifications/{notification_id}/read/`**

The request has no body. Require a normal FULL session and recipient ownership; return ownership-hidden `404` for another user's notification. In one transaction set `read_at` if it is NULL. Return `200` with the current notification representation in `data` and `{}` in `meta`; fields are decimal-string `id`, `type`, nullable decimal-string `pool_id` and `ride_request_id`, UTC `created_at`, and UTC `read_at`. Repeating the same recipient's read action returns the same current representation without another side effect. No read-all or unread-count route is included. Restricted sessions cannot list or mark notifications read.

**`COMP-NOTE POST /admin/complaints/{complaint_id}/notes/`**

The request is `{"note":"<text>"}`. Admin only; complaint must be accessible to Admin and not `RESOLVED`. Create one `ComplaintNote` tied to the complaint and acting Admin; API exposes no edit/delete operation. In one transaction return `201` with `data` containing decimal-string `id`, `complaint_id`, `admin_id`, the submitted `note`, and UTC `created_at`, plus empty `meta`. This uses existing schema fields and introduces no migration or new retention duration. Post-resolution evidence handling remains the approved policy; no new notes are accepted after resolution under selected OD-7.

**Owner-selected projection and repeat behavior**

`ADMIN-01` and ordinary Admin ride/pool details use only the selected operational projection: directly involved participant names, vehicle, status, seats, zone, fare/payment and status history. They omit phone, gender, exact coordinates/addresses and unrelated personal data. `ADMIN-08` queue entries omit `EmergencyReport.description`; Admin emergency detail may include it, while Passenger responses never do. `ADMIN-SENS-01` eligible complaint targets are complainant or complaint Driver; eligible emergency targets are reporter, pool Driver, or a Passenger whose ride is linked by `EmergencyReportRide`. Sensitive access remains one target and one individually requested field, audit-before-disclosure, with the approved field allowlist unchanged. Repeated same-actor state actions return `200` with current resulting representation and do not replay side effects; competing state changes retain source-defined conflicts.

### 5.3 Priority endpoint examples — authentication, account, profile, vehicle and availability

Section 5.3 contains the priority authentication, account, profile, vehicle, and availability examples, plus owner-approved AUTH-09. AUTH-08 is Admin provisioning, not a public endpoint. SAFE-06 is intentionally omitted because its action is absent from the approved proposal vocabulary; COMP-NOTE is a separate OD-7 addition in Section 5.5.

**Provenance labels:** **SOURCE-LOCKED** means required by a controlling authority; **SCHEMA-VERIFIED** means a current model/schema fact, not proof of API behavior; **OWNER-SELECTED** means a recorded owner selection for one of OD-1 through OD-10; **PROPOSED WIRE** means illustrative serialization, not a business requirement or additional owner decision; **UNRESOLVED** identifies only the missing authority described in Section 5.6. All examples use Section 4 envelopes. Endpoint status mappings follow Section 4 and source rules; unresolved serialization is marked explicitly.

#### Authentication

**`AUTH-01 POST /auth/register/`** — **SOURCE-LOCKED:** public Passenger/Driver registration; full name, phone, password and FEMALE/MALE gender; no public ADMIN. **SCHEMA-VERIFIED:** a challenge references an existing user, so the registration row precedes challenge creation. **PROPOSED WIRE:** field names and response. No normal session is issued here.

Request:

```json
{"full_name":"Nusrat Example","phone_number":"+8801XXXXXXXXX","password":"<password>","gender":"FEMALE","role":"PASSENGER"}
```

Success `201`:

```json
{"data":{"user_id":"<decimal-string>","role":"PASSENGER","phone_verified":false},"meta":{}}
```

The exact duplicate-phone and public-ADMIN error mapping remains subject to the shared no-enumeration and error rules; no unsupported distinction is added here.

**`AUTH-02 POST /auth/otp/request/`** — **SOURCE-LOCKED:** use purpose `PHONE_VERIFICATION`; never return the OTP in production. **OWNER-SELECTED (OD-4):** eligible/ineligible requests return the same shape; ineligible requests create no challenge. **PROPOSED WIRE:** field names.

Request:

```json
{"phone_number":"+8801XXXXXXXXX","purpose":"PHONE_VERIFICATION"}
```

Success `201` for either eligibility result (same status and shape are **PROPOSED WIRE** to avoid exposing eligibility):

```json
{"data":{"operation_handle":"<opaque-operation-handle>"},"meta":{}}
```

For a phone change, the authenticated Passenger/Driver first calls `PROF-02` for eligibility, then uses the same canonical endpoint with the new target number and purpose. **SOURCE-LOCKED:** the challenge belongs to the authenticated account and targets the new phone. **PROPOSED WIRE:** request keys and the reuse of the common operation-handle response.

```http
POST /api/v1/auth/otp/request/
Authorization: Bearer <normal-access-jwt>
Content-Type: application/json
```

```json
{"phone_number":"+8801YYYYYYYYY","purpose":"PHONE_CHANGE"}
```

Success uses the same response shape above. `AUTH-02` does not verify the OTP. The client sends the returned operation handle and code to `AUTH-03` with the current normal authenticated session:

```http
POST /api/v1/auth/otp/verify/
Authorization: Bearer <normal-access-jwt>
Content-Type: application/json
```

```json
{"operation_handle":"<opaque-operation-handle>","code":"<OTP>"}
```

Success `200` returns the consumed challenge ID, without applying the phone change:

```json
{"data":{"challenge_id":"<decimal-string>"},"meta":{}}
```

The client then calls `PROF-03` with that challenge ID and the current normal authenticated session. `PROF-02`, `AUTH-02`, `AUTH-03`, and `PROF-03` therefore retain separate eligibility, challenge-creation, verification, and mutation responsibilities.

**`AUTH-03 POST /auth/otp/verify/`** — **OWNER-SELECTED:** canonical verifier; successful `PHONE_VERIFICATION` consumes the challenge and issues a registration token with a five-minute lifetime. **SOURCE-LOCKED:** no OTP digit count. **PROPOSED WIRE:** JSON key names.

Request:

```json
{"operation_handle":"<opaque-operation-handle>","code":"<OTP>"}
```

Successful `PHONE_VERIFICATION` response `200`:

```json
{"data":{"challenge_id":"<decimal-string>","registration_token":"<opaque-token>","expires_at":"<UTC RFC 3339 timestamp>"},"meta":{}}
```

For other purposes, return the consumed `challenge_id` for the follow-up domain command; do not apply that mutation in `AUTH-03`.

**`AUTH-09 POST /auth/registration/complete/`** — owner-approved route. **OWNER-SELECTED:** accept only `Authorization: Bearer <registration_token>`; token lifetime is five minutes; only this route may accept it. Validate token subject, challenge ID, owner, `PHONE_VERIFICATION` purpose, consumed state and expiry. Atomically set `phone_verified_at` only where it is NULL. **SCHEMA-VERIFIED state field / OWNER-SELECTED replay rule:** only the transaction that wins this conditional transition may issue a normal session; do not add a proof-use field or other schema. The schema supports this application-level guard but does not independently enforce timestamp immutability. **PROPOSED WIRE:** request body and session response keys.

Request:

```http
POST /api/v1/auth/registration/complete/
Authorization: Bearer <registration_token>
Content-Type: application/json
```

```json
{"challenge_id":"<decimal-string>"}
```

First successful completion response `200`:

```json
{"data":{"user_id":"<decimal-string>","phone_verified":true,"access_token":"<normal-access-jwt>"},"meta":{}}
```

Set the normal refresh cookie only in this first successful response. Normal JWT authentication and every endpoint except `AUTH-09` reject the registration token. A replay returns the current safe completion result without changing state or issuing another session. If the first response is lost after the database commit, the replay still does not issue another session; the user can use `AUTH-04` to log in.

**`AUTH-04 POST /auth/login/`** — **SOURCE-LOCKED:** uniform public failure for unknown phone, wrong password and blocked/ineligible account; access/refresh lifetimes and cookie protections in §3.2. **OWNER-SELECTED:** OD-1/OD-3 envelope, statuses and cookie path. **PROPOSED WIRE:** body and user projection.

Request:

```json
{"phone_number":"+8801XXXXXXXXX","password":"<password>"}
```

Success `200`:

```json
{"data":{"access_token":"<normal-access-jwt>","user":{"id":"<decimal-string>","role":"PASSENGER","status":"ACTIVE"}},"meta":{}}
```

Set refresh token only as the approved cookie. Do not include it in JSON.

**`AUTH-05 POST /auth/refresh/`** — **SOURCE-LOCKED:** rotate refresh token and recheck current account permissions. **OWNER-SELECTED:** OD-1/OD-3 status and cookie rules. **PROPOSED WIRE:** no JSON body; send refresh cookie and CSRF/Origin headers.

Success `200`:

```json
{"data":{"access_token":"<new-normal-access-jwt>"},"meta":{}}
```

Set the rotated refresh cookie.

**`AUTH-06 POST /auth/logout/`** — **SOURCE-LOCKED:** revoke the current refresh session; enforce CSRF/Origin checks. **OWNER-SELECTED:** OD-1 selects `204 No Content`, with no body. **PROPOSED WIRE:** empty request body; send refresh cookie and CSRF/Origin headers.

**`AUTH-07 GET /auth/me/`** — **SOURCE-LOCKED:** return only the authenticated subject's permitted data; no gender or unrelated private data by default. **OWNER-SELECTED:** OD-1/OD-2 envelope, string ID and timestamp conventions. **PROPOSED WIRE:** response projection.

Success `200`:

```json
{"data":{"id":"<decimal-string>","full_name":"Nusrat Example","role":"PASSENGER","account_status":"ACTIVE","is_suspended":false,"phone_verified":true},"meta":{}}
```

`is_suspended` and `phone_verified` derive from `suspended_at` and `phone_verified_at`.

#### Account lifecycle

**`ACC-01 POST /account/deletion-request/`** — **SOURCE-LOCKED:** eligibility, role-specific work resolution, grace start after qualifying trip/pool resolution, and the 15-day period measured from `grace_started_at`. **OWNER-SELECTED:** OD-1/OD-2 response conventions. **PROPOSED WIRE:** names below.

Request: `{}`. Success `200` (this example represents an account whose qualifying trip/pool is still resolving):

```json
{"data":{"account_status":"DELETION_PENDING","deletion_requested_at":"<UTC RFC 3339 timestamp>","grace_started_at":null,"restore_deadline":null},"meta":{}}
```

When no qualifying trip/pool delays grace, set `grace_started_at` at request time and derive the deadline from it. When work is still resolving, populate these timestamps when grace actually starts; the deadline derives from that start time.

**`ACC-02 POST /account/restore/`** - **SOURCE-LOCKED:** password, phone OTP and explicit confirmation; restore does not lift suspension. **OWNER-SELECTED:** `AUTH-03` verifies only and this command applies the consumed owner-bound `ACCOUNT_RESTORE` challenge. **PROPOSED WIRE:** `challenge_id` identifies that existing challenge; no additional OTP verification occurs here.

```json
{"password":"<password>","confirmed":true,"challenge_id":"<decimal-string>"}
```

Success `200`:

```json
{"data":{"account_status":"ACTIVE","is_suspended":false},"meta":{}}
```

The example shows an account that is not suspended. The caller uses its existing FULL, TRIP_RESOLUTION, or RESTORE_ONLY session as authorized; the command does not mint an access token or refresh cookie. Authorization is re-evaluated after the status change, and an existing suspension remains in force.
**`ACC-03 GET /account/lifecycle/`** — **SOURCE-LOCKED:** self-only lifecycle and qualifying own-trip information, constrained by restricted-session privacy. **OWNER-SELECTED:** OD-1/OD-2 conventions. **PROPOSED WIRE:** field names/list representation.

Success `200`:

```json
{"data":{"account_status":"DELETION_PENDING","is_suspended":false,"grace_started_at":"<UTC RFC 3339 timestamp or null>","restore_deadline":"<UTC RFC 3339 timestamp or null>","restricted_ride_ids":[]},"meta":{}}
```

#### Profile

**`PROF-01 PATCH /profile/`** — **SOURCE-LOCKED:** update name only; protected role/phone/gender/status/suspension fields are not mass-assignable. **PROPOSED WIRE:** JSON key names.

Request `{"full_name":"Updated Name"}`. Success `200`:

```json
{"data":{"id":"<decimal-string>","full_name":"Updated Name"},"meta":{}}
```

**`PROF-02 POST /profile/phone-change/`** — **SOURCE-LOCKED:** current-password check, new-number validation/uniqueness, and block during the specified active ride or Driver pool. **OWNER-SELECTED:** eligibility validation only; `AUTH-02` creates the OTP challenge, `AUTH-03` verifies it, and `PROF-03` applies the change. **PROPOSED WIRE:** fields/response.

Request:

```json
{"new_phone_number":"+8801XXXXXXXXX","current_password":"<password>"}
```

Success `200`:

```json
{"data":{"eligible_for_phone_change":true},"meta":{}}
```

This endpoint does not create a challenge or return a challenge ID. After eligibility succeeds, request purpose `PHONE_CHANGE` through `AUTH-02`.

**`PROF-03 POST /profile/phone-change/confirm/`** — **SOURCE-LOCKED:** apply the new number after OTP verification, recheck uniqueness transactionally, and invalidate existing sessions after success. **OWNER-SELECTED:** `AUTH-03` is the only verifier; apply using the consumed owner-bound challenge ID. **PROPOSED WIRE:** body/response keys.

Request `{"challenge_id":"<decimal-string>"}`. Success `200`:

```json
{"data":{"phone_verified":true,"phone_number":"+8801XXXXXXXXX"},"meta":{}}
```

**`PROF-04 POST /profile/gender-change/`** — **SOURCE-LOCKED:** Passenger only; current password; FEMALE/MALE; phone OTP; 30-day cooldown; no active ride. **OWNER-SELECTED:** `AUTH-03` verifies only; this command applies the change using the consumed owner-bound challenge ID. **PROPOSED WIRE:** keys/response.

```json
{"new_gender":"FEMALE","current_password":"<password>","challenge_id":"<decimal-string>"}
```

Success `200`:

```json
{"data":{"gender":"FEMALE","next_change_allowed_at":"<UTC RFC 3339 timestamp>"},"meta":{}}
```

#### Vehicle

**`VEH-01 POST /vehicles/`** — **SOURCE-LOCKED:** own vehicle, supported types/capacities, AC rules and Driver eligibility. **SCHEMA-VERIFIED:** fields are `vehicle_type`, `model_name`, `ac_type`, `capacity`, and `status`. **PROPOSED WIRE:** model-facing keys.

```json
{"vehicle_type":"PRIVATE_CAR","model_name":"Bullet","ac_type":"NON_AC","capacity":3}
```

Success `201`:

```json
{"data":{"id":"<decimal-string>","vehicle_type":"PRIVATE_CAR","model_name":"Bullet","ac_type":"NON_AC","capacity":3,"status":"ACTIVE"},"meta":{}}
```

**`VEH-02 GET /vehicles/me/`** — **SOURCE-LOCKED:** own vehicle only. **OWNER-SELECTED:** OD-1/OD-2 envelope and ID convention. **PROPOSED WIRE:** response projection.

Success `200`:

```json
{"data":{"id":"<decimal-string>","vehicle_type":"PRIVATE_CAR","model_name":"Bullet","ac_type":"NON_AC","capacity":3,"status":"ACTIVE"},"meta":{}}
```

**`VEH-03 PATCH /vehicles/me/`** — **SOURCE-LOCKED:** allowed fields and edit restrictions; existing Pool capacity snapshots do not change. **SCHEMA-VERIFIED:** map model/seat aliases to `model_name`/`capacity`. **PROPOSED WIRE:** partial-update keys.

```json
{"model_name":"Updated model","capacity":4}
```

Success `200`:

```json
{"data":{"id":"<decimal-string>","model_name":"Updated model","capacity":4},"meta":{}}
```

#### Driver availability

**`DRV-01 POST /driver/availability/online/`** — **SOURCE-LOCKED:** eligible verified Driver and own active, non-suspended vehicle; one latitude/longitude sample is used only for eligibility and discarded. Client checks browser permission; server does not claim to prove permission or coordinate authenticity. **OWNER-SELECTED:** OD-1 action response. **PROPOSED WIRE:** coordinate keys/result.

```json
{"latitude":23.7806,"longitude":90.4070}
```

Success `200`:

```json
{"data":{"availability":"ONLINE"},"meta":{}}
```

Do not echo or persist coordinates. Attempt matching after commit; the response does not claim a match was found.

**`DRV-02 POST /driver/availability/offline/`** - **SOURCE-LOCKED:** Driver offline/unassignment requires a non-empty reason. If an OPEN pool exists, standard unassignment records the source reason that the Driver went offline; reject offline while an ACCEPTED, DRIVER_ARRIVED, STARTED, or INTERRUPTED pool exists. **OWNER-SELECTED:** OD-1/OD-10 action and replay conventions. **REV1 WIRE:** request key `reason`; response reports availability and the unassigned pool ID or `null`.

```json
{"reason":"Driver going offline"}
```

Success `200`:

```json
{"data":{"availability":"OFFLINE","unassigned_pool_id":null},"meta":{}}
```

The example response does not imply that an OPEN pool existed.
### 5.4 Remaining endpoint examples

The remaining inherited endpoint examples are recorded in Section 5.5. Paths and source-defined behavior come from Rev1 and controlling authorities. Wire serialization is distinguished from source-locked behavior in Section 5.6; no additional owner decisions are introduced.

### 5.5 Remaining Rev1 endpoint examples and selected additions

These examples cover the inherited Rev1 routes not already shown in Section 5.3, plus the separately selected COMP-NOTE route. AUTH-08 is Admin provisioning, not a public endpoint; SAFE-06 is intentionally omitted under the approved proposal action vocabulary. AUTH-09 is an owner-approved addition shown in Section 5.3. They apply Section 4 envelopes, decimal-string IDs, UTC timestamps, ownership/role checks, privacy projections, and shared error semantics. SOURCE-LOCKED identifies controlling authority requirements; SCHEMA-VERIFIED identifies current model/schema facts, not API behavior; OWNER-SELECTED identifies OD-1 through OD-10; PROPOSED WIRE identifies illustrative serialization only. Values in angle brackets are placeholders. No example adds a business rule.

#### Location, ride, pool, and payment

**`LOC-01 GET /locations/search/`** — **SOURCE-LOCKED:** authenticated Passenger/Driver; explicit submit; provider/cache rules in §§4 and 5.1. **PROPOSED WIRE:** query and item keys.

`GET /api/v1/locations/search/?q=<user-entered-query>`

`200`: `{"data":[{"label":"<provider label>","latitude":23.78,"longitude":90.40}],"meta":{"next_cursor":null}}`

**`LOC-02 GET /locations/reverse-geocode/`** — **SOURCE-LOCKED:** valid coordinates remain primary; when provider has no address, preserve coordinates and use blank label. **PROPOSED WIRE:** query/response key names.

`GET /api/v1/locations/reverse-geocode/?latitude=23.78&longitude=90.40`

`200`: `{"data":{"label":"","latitude":23.78,"longitude":90.40},"meta":{}}`

**`LOC-03 POST /locations/route-preview/`** — **SOURCE-LOCKED:** authenticated informational preview; distance and GeoJSON geometry; no duration or fare. **PROPOSED WIRE:** coordinate nesting, `distance_m` key, and geometry serialization.

Request: `{"origin":{"latitude":23.78,"longitude":90.40},"destination":{"latitude":23.79,"longitude":90.42}}`

`200`: `{"data":{"distance_m":2400,"geometry":{"type":"LineString","coordinates":[[90.40,23.78],[90.42,23.79]]}},"meta":{}}`

**`RIDE-01 POST /rides/`** — **SOURCE-LOCKED:** Passenger creates own request; server derives zone, distance and fare; reject client-supplied zone/fare/status/driver/pool; source eligibility and 750 m zone snap apply. **SCHEMA-VERIFIED:** RideRequest has coordinate/address, seats, preferences, payment method and share-phone fields. **PROPOSED WIRE:** request nesting, public preference names, and response projection.

Request: `{"pickup":{"latitude":23.78,"longitude":90.40,"address":"<address>"},"destination":{"latitude":23.79,"longitude":90.42,"address":"<address>"},"seats":1,"vehicle_preference":"ANY","ac_preference":"NOT_APPLICABLE","pool_preference":"ANY","payment_method":"CASH","share_phone":false}`

`201`: `{"data":{"id":"<ride-id>","status":"REQUESTED","seats":1},"meta":{}}`

**`RIDE-02 GET /rides/`** — **SOURCE-LOCKED:** authenticated subject's own rides only; no arbitrary passenger filter; apply terminal location suppression and post-pool privacy. **PROPOSED WIRE:** item projection/cursor query.

`GET /api/v1/rides/?cursor=<opaque-cursor>`

`200`: `{"data":[{"id":"<ride-id>","status":"<status>","seats":1,"requested_at":"<UTC timestamp>"}],"meta":{"next_cursor":null}}`

**`RIDE-03 GET /rides/{ride_id}/`** — **SOURCE-LOCKED:** role/active-membership projections in §3.4; ownership-hidden 404; omit terminal coordinates immediately. **PROPOSED WIRE:** projection field names.

`GET /api/v1/rides/<ride-id>/` → `200`: `{"data":{"id":"<ride-id>","status":"<status>","seats":1,"fare":null},"meta":{}}`

The `fare` value is present only in the Passenger's permitted representation; its proposed name and breakdown are listed in §5.6. The Driver receives final fare/payment only; a co-Passenger receives another active member's name and seat count only.

**`RIDE-04 POST /rides/{ride_id}/cancel/`** - **SOURCE-LOCKED:** Passenger cancellation reason is optional; if omitted, apply the source-required default history reason without asserting an unspecified literal. Only source-authorized states are cancellable; close membership/release capacity once and match after commit. **REV1 WIRE:** optional `reason`; response reports the cancelled ride and zero amount due.

`{"reason":"Change of plan"}` or `{}` - `200` `{"data":{"ride_id":"<ride-id>","status":"CANCELLED","amount_due_poisha":0},"meta":{}}`. For `{}`, the server applies the source-defined default history reason; no default text is specified here.
**`RIDE-05 PATCH /rides/{ride_id}/payment-method/`** — **SOURCE-LOCKED:** method is `CASH`, `BKASH`, or `NAGAD`; D5 prevents change after PAID; restricted exception only for own ride in qualifying resolving pool. **PROPOSED WIRE:** body/response keys.

Request: `{"payment_method":"BKASH"}` → `200`: `{"data":{"ride_id":"<ride-id>","payment_method":"BKASH","payment_status":"UNPAID"},"meta":{}}`

**`POOL-01 GET /pools/assigned/`** — **SOURCE-LOCKED:** Driver's own assignment only; no other Driver's pool; OD-6 selects polling while online and FULL; 15 seconds is only a proposed implementation interval. **PROPOSED WIRE:** collection projection/cursor.

`200`: `{"data":[{"id":"<pool-id>","status":"OPEN","created_at":"<UTC timestamp>"}],"meta":{"next_cursor":null}}`

**`POOL-02 GET /pools/{pool_id}/`** — **SOURCE-LOCKED:** assigned Driver or active Passenger membership only; source role-specific projections and ownership-hidden 404. **PROPOSED WIRE:** field projection.

`200`: `{"data":{"id":"<pool-id>","status":"<status>","seats_taken":1,"capacity_snapshot":3},"meta":{}}`

**`POOL-03 POST /pools/{pool_id}/accept/`** — **SOURCE-LOCKED:** assigned Driver, accepted within server's five-minute deadline, transition/lock rules, no repeat side effects. **PROPOSED WIRE:** bodyless action and response.

Request: `{}` → `200`: `{"data":{"id":"<pool-id>","status":"ACCEPTED"},"meta":{}}`

**`POOL-04 POST /pools/{pool_id}/reject/`** — **SOURCE-LOCKED:** assigned Driver rejects only eligible OPEN pool; reason required; unassign and rematch after commit. **PROPOSED WIRE:** reason key and resulting representation.

Request: `{"reason":"<non-empty reason>"}` → `200`: `{"data":{"id":"<pool-id>","status":"UNASSIGNED"},"meta":{}}`

**`POOL-05 POST /pools/{pool_id}/unassign/`** — **SOURCE-LOCKED:** assigned Driver only in eligible states; reason required; standard state/history/membership effects and post-commit matching. **PROPOSED WIRE:** reason key/response.

Request: `{"reason":"<non-empty reason>"}` → `200`: `{"data":{"id":"<pool-id>","status":"UNASSIGNED"},"meta":{}}`

**`POOL-06 GET /pools/{pool_id}/members/`** — **SOURCE-LOCKED:** active members/authorized Driver only; per-member visibility in §3.4. **PROPOSED WIRE:** list keys/projection.

`200`: `{"data":[{"ride_id":"<ride-id>","passenger_name":"<permitted name>","seats":1}],"meta":{"next_cursor":null}}`

**`RIDE-06 POST /rides/{ride_id}/arrive/`** — **SOURCE-LOCKED:** assigned Driver; only the approved transition into `DRIVER_ARRIVED`. **PROPOSED WIRE:** bodyless action response.

Request: `{}` → `200`: `{"data":{"id":"<ride-id>","status":"DRIVER_ARRIVED"},"meta":{}}`

**`RIDE-07 POST /rides/{ride_id}/start/`** — **SOURCE-LOCKED:** assigned Driver; only approved `DRIVER_ARRIVED` to `STARTED` transition; late joins are not allowed. **PROPOSED WIRE:** bodyless action response.

Request: `{}` → `200`: `{"data":{"id":"<ride-id>","status":"STARTED"},"meta":{}}`

**`RIDE-08 POST /rides/{ride_id}/complete/`** — **SOURCE-LOCKED:** complete per ride; never block on location; use `LOCATION_UNVERIFIED`; do not submit or reuse a location sample. **PROPOSED WIRE:** response field names.

Request: `{}` → `200`: `{"data":{"id":"<ride-id>","status":"COMPLETED","completion_flag_code":"LOCATION_UNVERIFIED"},"meta":{}}`

**`RIDE-09 POST /rides/{ride_id}/mark-paid/`** — **SOURCE-LOCKED:** own pool Driver only; ride must be COMPLETED; payment record is on its membership; only an UNPAID membership changes to PAID. **PROPOSED WIRE:** bodyless action/response.

Request: `{}` → `200`: `{"data":{"ride_id":"<ride-id>","payment_status":"PAID","paid_at":"<UTC timestamp>"},"meta":{}}`

**`PAY-01 GET /rides/{ride_id}/fare/`** — **SOURCE-LOCKED:** Passenger sees own fare breakdown; assigned Driver sees final fare/payment only; other Passengers do not see fare/payment. **SCHEMA-VERIFIED:** `subtotal_poisha`, `discount_poisha`, `final_poisha`, and membership payment fields. **PROPOSED WIRE:** representation and exact status behavior.

Passenger example: `200` → `{"data":{"subtotal_poisha":6000,"discount_poisha":1200,"final_poisha":4800,"payment_status":"UNPAID"},"meta":{}}`. Driver representation omits discount breakdown; co-Passenger representation omits the fare entirely.

**`PAY-02 GET /driver/income-summary/`** — **SOURCE-LOCKED:** only collected/pending totals grouped by the three payment methods; no date filters, count, ledger or KPI. **PROPOSED WIRE** (totals meaning fixed; names from §5.2):

`200`: `{"data":{"collected_poisha":{"CASH":0,"BKASH":0,"NAGAD":0},"pending_poisha":{"CASH":0,"BKASH":0,"NAGAD":0}},"meta":{}}`

#### Safety, complaints, and notifications

**`SAFE-01 POST /emergencies/`** — **SOURCE-LOCKED:** Driver may report only from STARTED; category from the schema enum; link affected rides and interrupt them transactionally; Passenger projection excludes description. **PROPOSED WIRE:** ride reference, optional description, and response keys.

Request: `{"ride_id":"<ride-id>","category":"VEHICLE_BREAKDOWN","description":"<optional details>"}` → `201`: `{"data":{"id":"<report-id>","category":"VEHICLE_BREAKDOWN","created_at":"<UTC timestamp>"},"meta":{}}`

**`SAFE-02 GET /emergencies/{report_id}/`** — **SOURCE-LOCKED:** authorized participants only; Driver/report owner sees permitted detail; involved Passenger sees category/status only; Admin detail may include description, queue may not. **PROPOSED WIRE:** role projections/status key.

`GET /api/v1/emergencies/<report-id>/` → role-specific `200`: `{"data":{"id":"<report-id>","category":"ACCIDENT","status":"<derived status>"},"meta":{}}`

**`SAFE-03 POST /emergencies/{report_id}/resolve/`** - **SOURCE-LOCKED:** Driver resumes one ride linked to this report while that ride remains `INTERRUPTED`; the report itself remains unresolved for Admin review. This is distinct from `ADMIN-09`, which resolves the report. **REV1 WIRE / SCHEMA MAPPING:** identify the linked ride by `ride_id`; this command performs resume only.

Request: `{"ride_id":"<ride-id>"}` - `200`: `{"data":{"ride_id":"<ride-id>","status":"STARTED"},"meta":{}}`
**`SAFE-04 POST /emergencies/{report_id}/completion-proposals/`** — **SOURCE-LOCKED:** reporting Driver proposes for the specific interrupted ride; one pending per ride; no reason field or expiry. **PROPOSED WIRE:** ride ID field.

Request: `{"ride_id":"<interrupted-ride-id>"}` → `201`: `{"data":{"id":"<proposal-id>","ride_id":"<ride-id>","status":"PENDING"},"meta":{}}`

**`SAFE-05 POST /emergency-completion-proposals/{proposal_id}/confirm/`** — **SOURCE-LOCKED:** only the related Passenger confirms pending proposal; record action/history and transition per approved lifecycle. **PROPOSED WIRE:** bodyless response.

Request: `{}` → `200`: `{"data":{"id":"<proposal-id>","status":"CONFIRMED"},"meta":{}}`

**`COMP-01 POST /complaints/`** — **SOURCE-LOCKED:** Passenger reports own eligible ride; source enum category; optional description; derive Driver from membership history; seven-day window and unique ride/Driver. **PROPOSED WIRE:** description/category keys.

Request: `{"ride_id":"<ride-id>","category":"UNSAFE_DRIVING","description":"<optional details>"}` → `201`: `{"data":{"id":"<complaint-id>","status":"OPEN","category":"UNSAFE_DRIVING","created_at":"<UTC timestamp>"},"meta":{}}`

**`COMP-02 GET /complaints/mine/`** — **SOURCE-LOCKED:** Passenger's own safe complaint state only; keep evidence private. **PROPOSED WIRE:** collection shape.

`200`: `{"data":[{"id":"<complaint-id>","ride_id":"<ride-id>","category":"<category>","status":"<status>","created_at":"<UTC timestamp>"}],"meta":{"next_cursor":null}}`

**`COMP-03 GET /driver/complaint-notices/`** — **SOURCE-LOCKED:** Driver sees category and `admin_message` only after WARNING; no identity, complainant description, or notes. **PROPOSED WIRE:** collection keys.

`200`: `{"data":[{"category":"<category>","admin_message":"<warning message>"}],"meta":{"next_cursor":null}}`

**`COMP-04 POST /admin/complaints/{complaint_id}/review/`** - **SOURCE-LOCKED:** Admin may move `OPEN` to `UNDER_REVIEW`; no review-start audit action exists. The authority does not classify review as an exceptional audited action requiring a reason. **REV1 WIRE:** bodyless command.

`{}` - `200`: `{"data":{"complaint_id":"<complaint-id>","status":"UNDER_REVIEW"},"meta":{}}`
**`COMP-05 POST /admin/complaints/{complaint_id}/decision/`** — **SOURCE-LOCKED:** decision is WARNING/SUSPEND/NO_ACTION; separate mandatory audit `reason` and `decision_note`; `admin_message` required only for WARNING; SUSPEND audit/state change atomic. **PROPOSED WIRE:** keys/response.

Request: `{"decision":"WARNING","reason":"<non-empty audit reason>","decision_note":"<decision record>","admin_message":"<Driver-visible warning>"}` → `200`: `{"data":{"id":"<complaint-id>","status":"RESOLVED","decision":"WARNING","decided_at":"<UTC timestamp>"},"meta":{}}`

**`COMP-NOTE POST /admin/complaints/{complaint_id}/notes/`** — **SOURCE-LOCKED/OWNER-SELECTED:** Admin-only, create-only; unresolved complaint only; no edit/delete; use existing ComplaintNote fields. **PROPOSED WIRE:** already selected shape in §5.2.

Request: `{"note":"<internal Admin note>"}` → `201`: `{"data":{"id":"<note-id>","complaint_id":"<complaint-id>","admin_id":"<admin-id>","note":"<internal Admin note>","created_at":"<UTC timestamp>"},"meta":{}}`

**`NOTIF-01 GET /notifications/`** — **SOURCE-LOCKED/OWNER-SELECTED:** FULL session only, recipient-owned rows, five allowed types, 30-day retention, no unread count/read-all; cursor convention in §4. **PROPOSED WIRE:** cursor parameter and projection.

`200`: `{"data":[{"id":"<notification-id>","type":"TRIP_INTERRUPTED","pool_id":"<pool-id-or-null>","ride_request_id":"<ride-id-or-null>","created_at":"<UTC timestamp>","read_at":null}],"meta":{"next_cursor":null}}`

**`NOTIF-02 POST /notifications/{notification_id}/read/`** — **SOURCE-LOCKED/OWNER-SELECTED:** bodyless, recipient-owned, FULL session; set `read_at` once; repeated action returns current representation. **PROPOSED WIRE:** follows exact field set in §5.2.

Request: `{}` → `200`: `{"data":{"id":"<notification-id>","type":"TRIP_INTERRUPTED","pool_id":"<pool-id-or-null>","ride_request_id":"<ride-id-or-null>","created_at":"<UTC timestamp>","read_at":"<UTC timestamp>"},"meta":{}}`

#### Admin and governance

All Admin examples require Admin authorization. State-changing Admin actions require a nonblank audit `reason`, the matching existing audit enum, and an atomic state/history/audit transaction. Same-actor replay returns current representation without repeating effects. Response examples are candidate wire projections only.

**`ADMIN-01 GET /admin/users/`** — **SOURCE-LOCKED:** operational projection, directly involved names and ride/pool/vehicle/fare/payment/history only; exclude phone, gender, exact location and unrelated personal data. **PROPOSED WIRE:** filters and fields.

`200`: `{"data":[{"id":"<user-id>","full_name":"<name>","role":"DRIVER","account_status":"ACTIVE","is_suspended":false}],"meta":{"next_cursor":null}}`

**`ADMIN-02 POST /admin/users/{user_id}/suspend/`** — **SOURCE-LOCKED:** required reason; `USER_SUSPEND`; source role-specific cancellation/unassignment effects; STARTED/INTERRUPTED work continues.

Request: `{"reason":"<non-empty reason>"}` → `200`: `{"data":{"id":"<user-id>","is_suspended":true},"meta":{}}`

**`ADMIN-03 POST /admin/users/{user_id}/reactivate/`** — **SOURCE-LOCKED:** required reason; `USER_REACTIVATE`; does not clear deletion-pending or restore cancelled work.

Request: `{"reason":"<non-empty reason>"}` → `200`: `{"data":{"id":"<user-id>","is_suspended":false},"meta":{}}`

**`ADMIN-04 POST /admin/vehicles/{vehicle_id}/suspend/`** — **SOURCE-LOCKED:** required reason; `VEHICLE_SUSPEND`; apply source pool effects.

Request: `{"reason":"<non-empty reason>"}` → `200`: `{"data":{"id":"<vehicle-id>","status":"SUSPENDED"},"meta":{}}`

**`ADMIN-05 POST /admin/vehicles/{vehicle_id}/reactivate/`** — **SOURCE-LOCKED:** required reason; `VEHICLE_REACTIVATE`; does not put Driver online or start matching.

Request: `{"reason":"<non-empty reason>"}` → `200`: `{"data":{"id":"<vehicle-id>","status":"ACTIVE"},"meta":{}}`

**`ADMIN-06 POST /admin/pools/{pool_id}/force-unassign/`** — **SOURCE-LOCKED:** required reason; `POOL_FORCE_UNASSIGN`; only source-authorized pre-start states; atomic history/audit; rematch after commit.

Request: `{"reason":"<non-empty reason>"}` → `200`: `{"data":{"id":"<pool-id>","status":"UNASSIGNED"},"meta":{}}`

**`ADMIN-07 POST /admin/rides/{ride_id}/cancel/`** — **SOURCE-LOCKED:** required reason; `RIDE_CANCEL`; source-authorized states only; completed rides are immutable; status/history/audit atomic.

Request: `{"reason":"<non-empty reason>"}` → `200`: `{"data":{"id":"<ride-id>","status":"CANCELLED"},"meta":{}}`

**`ADMIN-08 GET /admin/emergencies/`** — **SOURCE-LOCKED:** queue operational metadata excludes description; status is derived from resolution fields. **PROPOSED WIRE:** filters/list keys.

`200`: `{"data":[{"id":"<report-id>","category":"ACCIDENT","reported_by_id":"<user-id>","created_at":"<UTC timestamp>","resolved_at":null}],"meta":{"next_cursor":null}}`

**`ADMIN-09 POST /admin/emergencies/{report_id}/resolve/`** — **SOURCE-LOCKED:** Admin resolves report, not ride; set `resolved_at`/`resolved_by`; `EMERGENCY_RESOLVE`; required audit reason. **PROPOSED WIRE:** body/response.

Request: `{"reason":"<non-empty reason>"}` → `200`: `{"data":{"id":"<report-id>","resolved_at":"<UTC timestamp>","resolved_by":"<admin-id>"},"meta":{}}`

**`ADMIN-10 GET /admin/audit-logs/`** — **SOURCE-LOCKED:** read-only, append-only audit record projection; never expose credentials, OTPs, tokens or full request payloads. **PROPOSED WIRE:** filters/fields.

`200`: `{"data":[{"id":"<audit-id>","action":"USER_SUSPEND","target_type":"USER","target_id":"<user-id>","reason":"<recorded reason>","created_at":"<UTC timestamp>"}],"meta":{"next_cursor":null}}`

**`ADMIN-SENS-01 POST /admin/sensitive-access/`** - **SOURCE-LOCKED/OWNER-SELECTED (OD-9):** one directly involved target; exactly one typed incident reference; one requested field (`phone` or `gender`); non-empty reason; audit-before-disclosure. No GPS, passwords, OTPs, tokens, unrelated data, or additional user fields are returned.

**Request schema:** required `target_user_id` (positive decimal-string ID), exactly one of `complaint_id` or `emergency_report_id` (positive decimal-string ID; omit the other property), `field` (`phone` or `gender`), and `reason` (non-empty string; whitespace-only is rejected). No additional request properties are accepted.

Phone example:

```json
{"target_user_id":"<user-id>","complaint_id":"<complaint-id>","field":"phone","reason":"<non-empty reason>"}
```

Success `200` for `field: "phone"`:

```json
{"data":{"phone":"<phone value>"},"meta":{}}
```

Success `200` for `field: "gender"`:

```json
{"data":{"gender":"FEMALE"},"meta":{}}
```

The response `data` object contains exactly one property: the selected `UserAccount` field. It does not repeat the target or incident reference. `phone` is a string or null; `gender` is `FEMALE`, `MALE`, or null, matching existing schema nullability. The request must identify a target directly involved in the cited complaint/emergency. In the same transaction, write the existing `SENSITIVE_ACCESS` audit row with its typed incident reference and reason before disclosure; if the audit write fails, return no sensitive value. Failed/denied attempts follow Section 3.4 audit rules. The field names and response serialization specify the API contract and add no business rule or schema field.

### 5.6 Source/schema dispositions and wire specification

No owner decisions beyond OD-1 through OD-10 are recorded. The following items are resolved from controlling sources, prior explicit owner decisions, inherited Rev1 examples where compatible, and the current Stage 1 schema. JSON field naming and serialization specify the contract; they do not add business rules:

- **Endpoint example fields:** retain inherited Rev1 request/response names where they do not conflict with later source or owner requirements; use current model fields or explicitly documented API aliases for schema-backed values. Examples remain draft contract text and do not add business rules. Labels mark source-locked behavior, owner-selected conventions, schema facts, and proposed wire serialization separately.
- **SAFE-03:** Driver resumes an individually linked `INTERRUPTED` ride; the emergency report remains unresolved for Admin. `ADMIN-09` is the separate report-resolution action. The request identifies the linked ride by `ride_id`.
- **COMP-04:** bodyless Admin transition `OPEN` to `UNDER_REVIEW`. The authority lists no review-start audit action and does not make review an exceptional action requiring a reason. No audit row or reason field is added.
- **RIDE-04:** Passenger cancellation reason is optional; omission uses the source-required default history reason. The source does not provide the default text, so none is invented. The response reports cancellation with amount due zero.
- **DRV-02:** offline/unassignment requires a non-empty reason under the source transition rule; the inherited `reason` request key is retained. If an OPEN pool is unassigned, record that the Driver went offline.
- **ACC-02:** restore uses password, explicit confirmation, and the consumed owner/purpose-bound `ACCOUNT_RESTORE` challenge ID after `AUTH-03` verification. The existing authorized session is re-evaluated after status changes; restore does not mint a session or lift suspension.
- **PROF-03 / PROF-04:** `OtpChallenge.target_phone` supplies the requested PHONE_CHANGE number; GENDER_CHANGE submits the source-required new gender to the authenticated mutation command with the consumed challenge ID. No schema field is added.

**ADMIN-SENS-01 serialization:** the request uses one scalar `target_user_id`, exactly one typed incident ID, `field`, and `reason`; the response returns only the requested nullable `phone` or `gender` property inside the OD-1 envelope. The selected OD-9 restrictions, Rev5 typed-incident/audit requirements, AdminAuditLog typed references, and UserAccount field/nullability schema determine the permitted content. The explicit JSON keys above are contract serialization only. Rev1 description disclosure is superseded by the selected field allowlist . No additional owner decision or schema change is introduced.

## 6. API-to-database/repository crosswalk

This crosswalk reflects committed models, migrations, API routes, and services at HEAD `6ce198c` (including the Stage 2 implementation commit `696bf5b` and the B7 test commit). **IMPLEMENTED IN CODE; BACKEND SUITE 105/105 PASS; REQUIREMENT-LEVEL VERIFICATION INCOMPLETE** means the route or service source is present; it does not certify requirement completeness, deployment, or behavior. **PARTIALLY IMPLEMENTED** identifies a known boundary where code exists but required operational or client-side work is absent. **NOT IMPLEMENTED** identifies an absent endpoint or client capability. The database catalog figures below are historical inspection evidence and were not rechecked against this HEAD during this documentation update.

| API resources/workflows | Existing model/table and relevant fields or controls | Current repository state |
|---|---|---|
| Accounts, roles, suspension, deletion | `accounts.UserAccount`, `DriverProfile`, `GenderChangeHistory` | **IMPLEMENTED IN CODE / SUITE PASS, REQUIREMENT COVERAGE INCOMPLETE:** models/migration, account APIs/services, restricted-access permissions, versioned JWT authentication, and deletion/restore/availability workflows are present. Behavior, edge cases, and source-rule completeness remain unverified. |
| OTP, login, rate limits, sessions | `OtpChallenge`, `RateLimitCounter`, `LoginIpState`, `UserAccount.phone_verified_at` and `token_version`; SimpleJWT blacklist | **IMPLEMENTED IN CODE / SUITE PASS, REQUIREMENT COVERAGE INCOMPLETE:** OTP challenge, delivery, login, registration completion, refresh/logout, CSRF, and token-version code are present. Production delivery/provider configuration and contract-wide auth/security verification remain outstanding. |
| Vehicles and availability | `vehicles.Vehicle`; `DriverProfile.is_online` | **IMPLEMENTED IN CODE / SUITE PASS, REQUIREMENT COVERAGE INCOMPLETE:** vehicle create/read/update and Driver online/offline APIs are present. Permissions, privacy and lifecycle behavior remain unverified. No persistent GPS table exists; online sample is not completion evidence. |
| Ride requests, pools, matching and membership | `RideRequest`, `Pool`, `PoolMembership`, `RideStatusHistory` | **IMPLEMENTED IN CODE / SUITE PASS, REQUIREMENT COVERAGE INCOMPLETE:** ride create/list/detail/cancel/payment method, pool read/accept/reject/unassign, lifecycle actions, fare/income reads, matching, and timeout command are present. Source-wide acceptance, fare, matching, and concurrency behavior remain unverified. D5 database migration is present. |
| Emergency reports and ride resolution | `EmergencyReport`, `EmergencyReportRide` | **IMPLEMENTED IN CODE / SUITE PASS, REQUIREMENT COVERAGE INCOMPLETE:** emergency create/detail/Admin resolution and Driver ride resume APIs are present. Participant privacy and atomic workflow behavior remain unverified. |
| Emergency completion proposals | `EmergencyCompletionProposal`, `EmergencyCompletionProposalAction` | **IMPLEMENTED IN CODE / SUITE PASS, REQUIREMENT COVERAGE INCOMPLETE:** proposal create/confirm/withdraw APIs and migrations/constraints are present. B7 and full proposal acceptance verification remain outstanding. The focused omission is corrected in the reconciled overview and Safety/Emergency SVGs; full ERD alignment remains outstanding. |
| Complaints and notes | `DriverComplaint`, `ComplaintNote` | **IMPLEMENTED IN CODE / SUITE PASS, REQUIREMENT COVERAGE INCOMPLETE:** Passenger create/list, Driver warning notice, Admin review/decision/note APIs and supporting code are present. Privacy, evidence lifecycle, and transition acceptance remain unverified. No ComplaintNote append-only DB rule is added. |
| Notifications | `Notification` | **IMPLEMENTED IN CODE / SUITE PASS, REQUIREMENT COVERAGE INCOMPLETE:** list and mark-one-read APIs are present; producers appear in workflow code. Recipient, transaction, privacy, and retention behavior have not been acceptance-verified. |
| Admin/security | `AdminAuditLog`, `SecurityEvent` | **IMPLEMENTED IN CODE / SUITE PASS, REQUIREMENT COVERAGE INCOMPLETE:** Admin user/ride/pool/emergency/audit/complaint/vehicle actions and sensitive-access API/services are present. Audit-before-disclosure, failure auditing, allowlist, and transaction requirements remain unverified. |
| Phase 1 location/provider | Ride coordinate/address fields; provider configuration in location code | **PARTIALLY IMPLEMENTED:** search, reverse-geocode, and route-preview APIs/provider adapter are present. Live provider, policy/attribution, rate-limit, cache, and 502/503 verification remain outstanding. No persistent Driver GPS sample exists. |

The committed API route registry is `backend/api/urls.py`, mounted under `/api/v1/` by `backend/config/urls.py`. The route/service inventory does not include public Admin registration (`AUTH-08`) or Passenger proposal rejection (`SAFE-06`), both intentionally excluded by this contract. The frontend polling interval and React product/API integration are not implemented in this backend commit.

### 6.3 Field mapping corrections required in the endpoint schemas

These are schema facts, not new business rules. Rev1's JSON names may remain API aliases only if Rev2 states the mapping explicitly:

| API concept / Rev1 field | Existing schema field | Contract correction |
|---|---|---|
| `phone_number`, `account_status`, `is_suspended` | `UserAccount.phone`, `status`, and `suspended_at` | Mark `phone_number`/`account_status` as API aliases; derive `is_suspended` from `suspended_at IS NOT NULL`. |
| vehicle `name`, `passenger_capacity`, `is_suspended` | `Vehicle.model_name`, `capacity`, `status` | Map aliases explicitly or use model-facing JSON names. |
| ride fare/payment status | `PoolMembership.subtotal_poisha`, `discount_poisha`, `final_poisha`, `payment_status`, `paid_at`, `paid_by_driver_id` | Correct Rev1 PAY-01/RIDE-09 mapping: these are membership fields, not RideRequest fields. |
| `EmergencyReport.status` | No stored status column; `resolved_at` and `resolved_by_id` are paired | If exposed, `OPEN`/`RESOLVED` is a derived API representation, not a database field. |
| OTP `purpose` | `OtpChallenge.Purpose` choices | Use exactly `PHONE_VERIFICATION`, `PHONE_CHANGE`, `GENDER_CHANGE`, `ACCOUNT_RESTORE`; no `REGISTRATION` enum. |
| ride pickup/destination data | `RideRequest.pickup_lat`, `pickup_lng`, `dest_lat`, `dest_lng`, address fields, `pickup_zone`, `destination_zone`, `distance_m` | Client does not authoritatively set zones or fare/distance; coordinates/addresses are suppressed from responses at terminal status and cleared by retention policy. |

No schema migration is identified for these API aliases. The separate completion-location data source is absent and remains an approval/dependency item, not a field to assume exists.

### 6.1 Historical read-only database evidence

The earlier review recorded a read-only PostgreSQL 16.16 catalog inspection with 29 public tables, 40 non-internal triggers, and the listed Stage 1/proposal migrations. Those figures are historical evidence from before the current implementation commit and were not rechecked against HEAD `696bf5b` for this update.

Catalog inspection is **not** a test run, constraint suite, trigger behavior verification, privilege test, or B7 concurrency verification. Historical Stage 1 results remain historical and are not repeated as newly executed.

### 6.2 ERD-to-schema result

The seven original PNG diagrams remain unchanged. The reconciled overview and Safety/Emergency SVGs now include the model-confirmed `EmergencyCompletionProposal` and `EmergencyCompletionProposalAction` extension and its key relationships. The models define the proposal/action records and the action?s proposal foreign key; committed migrations enforce the proposal?s composite references to pool_membership and pool, along with integrity rules. This focused correction addresses the identified omission. Full ERD-to-schema reconciliation across all relationships and the live database remains **OUTSTANDING**; the update does not alter schema.

## 7. Disposition of every Rev1 Section 24 item

The table separates source resolution, the recorded OD-1 through OD-10 selections, and execution. Those selections are reflected below; code presence does not mean the endpoint behavior or test is verified.

| Rev1 ID | Disposition | Resolution / remaining work |
|---|---|---|
| API-OPEN-01 | OWNER-SELECTED CONVENTION; TECHNICAL CHECK | OD-1 selects option A: `{data,meta}` success, sanitized `error` envelope, selected status mappings; logout is 204 with no body. Preserve source-defined 401/403/404/409. |
| API-OPEN-02 | PARTLY SOURCE-RESOLVED; OWNER-SELECTED CONVENTION | OD-1 selects option A: validation 400, rate limit 429, provider outage 503, invalid upstream 502, safe unexpected/audit failure 500, standard GET 200/create 201/action 200; preserve locked semantics. |
| API-OPEN-03 | SCHEMA-RESOLVED / OWNER-SELECTED CONVENTION | Path IDs are positive decimal representations of bigint PKs; OD-2 selects decimal-string JSON IDs. |
| API-OPEN-04 | OWNER-SELECTED CONVENTION; TECHNICAL CHECK | OD-2 selects cursor pagination and stable `(created_at DESC,id DESC)` ordering where available. No page-size maximum was selected. |
| API-OPEN-05 | OWNER-SELECTED CONVENTION; TECHNICAL CHECK | OD-3 selects option B: keep Rev1 routes and set cookie Path `/api/v1/auth/`; Secure/HttpOnly/SameSite=Lax/CSRF remain locked. Cookie name is an implementation setting. |
| API-OPEN-06 | SOURCE-RESOLVED; TECHNICAL CHECK | Use `token_version` validation on every authenticated request and revoke/blacklist refresh tokens at invalidation. Implement and test; no policy choice remains. |
| API-OPEN-07 | SOURCE/PRIOR OWNER DECISION RESOLVED; TECHNICAL CHECK | Development-only simulated sink, clearly labeled; never expose OTP in production response/logs. Implement environment separation and test. |
| API-OPEN-08 | SOURCE-RESOLVED; OD-4 AND OWNER PHONE-CHANGE DECISION RECORDED | `PROF-02` performs eligibility validation; `AUTH-02` creates the `PHONE_CHANGE` challenge; `AUTH-03` verifies; `PROF-03` applies using the consumed owner-bound challenge ID. Old number stays active until success; invalidate sessions after the change. No duplicate challenge creation or verification. |
| API-OPEN-09 | SOURCE-RESOLVED; TECHNICAL CHECK | Passenger-only, current password, FEMALE/MALE, phone OTP, 30-day cooldown, blocked during active ride. Use the shared OTP challenge flow selected in OD-4. |
| API-OPEN-10 | PRIOR OWNER DECISION RESOLVED; TECHNICAL CHECK | Browser permission gate; one coordinate sample submitted, range checked, used only for Online eligibility, then discarded; server does not assert permission/authenticity. |
| API-OPEN-11 | SOURCE-RESOLVED SEMANTICS; OD-5 SELECTED; TECHNICAL CHECK | Authenticated Passenger/Driver; explicit-submit Nominatim adapter, 24h normalized-query cache, provider-policy compliance, rate limiting and attribution. Valid no-address reverse-geocode result preserves coordinates and returns blank address. |
| API-OPEN-12 | SOURCE-RESOLVED SEMANTICS; OD-5 SELECTED | Authenticated Passenger/Driver; route preview is informational only and returns distance plus GeoJSON geometry, not fare/matching input. Temporary outage 503; invalid/upstream response 502. |
| API-OPEN-13 | SOURCE-RESOLVED | Reject points farther than 750m from configured zone point; server selects the zone. Error envelope/status follows OD-1. |
| API-OPEN-14 | SOURCE-RESOLVED | `find_compatible` remains internal/read-only; no public candidate-pool endpoint. Participant reads still enforce ownership. |
| API-OPEN-15 | BUSINESS RULE SOURCE-RESOLVED; OD-6 SELECTED | 5-minute server acceptance deadline and `DRIVER_POOL_ASSIGNED` notification are fixed. OD-6 selects polling of assigned pools and notifications while Driver is online; 15 seconds is a proposed implementation interval, not a source business rule, and does not extend the deadline. |
| API-OPEN-16 | SOURCE-RESOLVED; TECHNICAL CHECK | Fare parameters/formula and 4800/7200 examples are fixed. Add calculator golden tests; see §8. |
| API-OPEN-17 | SOURCE-RESOLVED; TECHNICAL CHECK | Apply A8 and the §3.2 mode matrix. Restricted refresh rechecks current state/ownership; no notifications in restricted modes. |
| API-OPEN-18 | OWNER DECISIONS ALREADY RECORDED; TECHNICAL CHECK | Proposal states/actions, closure reason, one pending, history and no-expiry behavior are fixed by prior owner decisions and present schema. Build service tests; no new owner decision. |
| API-OPEN-19 | BUSINESS DECISION RESOLVED; OD-7 SELECTED; SCHEMA-SUPPORTED | Separate create-only Admin `POST /admin/complaints/{complaint_id}/notes/`; only while complaint unresolved. `ComplaintNote` is Admin-only; `internal_notes` unused; no DB append-only trigger; existing post-resolution evidence policy applies without an invented duration. |
| API-OPEN-20 | SOURCE-RESOLVED; TECHNICAL CHECK | Complaint transitions, decision fields, warning-only `admin_message`, duplicate-decision rejection and no review-start audit action are fixed. Preserve `decision_note` distinct from audit `reason`. |
| API-OPEN-21 | SOURCE-RESOLVED; TECHNICAL CHECK | Five approved notification types, recipients, refs, transaction/commit behavior, privacy and 30-day retention are fixed. |
| API-OPEN-22 | PARTLY SCHEMA-RESOLVED; OD-8 SELECTED; SCHEMA-SUPPORTED | `read_at` exists; list plus recipient-owned mark-one-read selected. No read-all or unread-count route. |
| API-OPEN-23 | SOURCE-RESOLVED SEMANTICS; OD-9 SELECTED | Ordinary Admin projection contains directly involved names, vehicle, status, seats, zone, fare/payment and history; phone, gender, exact location and unrelated personal data excluded. |
| API-OPEN-24 | SOURCE-RESOLVED FOR CURRENT PHASE 1; TECHNICAL CHECK | No qualifying sample source exists in Stage 1; the approved online sample is not completion evidence. Therefore Phase 1 completion uses `LOCATION_UNVERIFIED`, never blocks, until a separately approved fresh evidence source exists. No new GPS/schema feature is introduced. |
| API-OPEN-25 | SOURCE/PRIOR OWNER DECISION RESOLVED; TECHNICAL CHECK | One directly involved target, one typed incident ref, non-empty reason, phone or gender individually, audit before disclosure; pre-validation FAILED/null-ref handling follows schema. |
| API-OPEN-26 | TECHNICAL/DOCUMENTATION GATE | Proposal/action tables are in DB but absent from all seven reconciled SVGs. Reconcile without altering originals, then verify; not an owner policy choice. |
| API-OPEN-27 | PARTLY SOURCE-RESOLVED; OD-5 SELECTED; TECHNICAL CHECK | Valid reverse-geocode no-address result preserves coordinates and blanks the address; outage is 503 and invalid/upstream response 502. Provider procurement remains Stage 10. |
| API-OPEN-28 | BUSINESS RULE SOURCE-RESOLVED; OD-10 SELECTED | Matching attempts are idempotent; cancellation releases seats once; no generic `Idempotency-Key` is required. Same-actor replay returns 200/current result without repeating side effects; competing transitions retain 409. |
| API-OPEN-29 | SOURCE/SCHEMA-RESOLVED; TECHNICAL CHECK | Existing `Action`/`TargetType`, mandatory audit reason, typed refs and safe metadata are fixed. No enum expansion; verify all Admin action mappings. |
| API-OPEN-30 | EXECUTION GATE | B7 is not a policy decision; required PostgreSQL 16 service/API acceptance tests remain unrun/unimplemented. |
| API-OPEN-31 | SOURCE-RESOLVED; TECHNICAL CHECK | Driver summary is only collected and pending amounts grouped by CASH/BKASH/NAGAD. Remove Rev1 date filters and other analytics; exact JSON can be represented as three method totals per status. |
| API-OPEN-32 | OWNER-RESOLVED; TECHNICAL CHECK | Registration verification uses `AUTH-03` plus the five-minute registration-scoped bearer token and owner-approved `AUTH-09 POST /auth/registration/complete/`. The endpoint must conditionally update `phone_verified_at` from NULL as its application-level replay guard; only the winning transition may issue a normal session. The database does not independently enforce timestamp immutability. No additional schema field is required. Implement and verify against the existing schema. |
| API-OPEN-33 | SOURCE-RESOLVED FOR CURRENT PHASE 1; TECHNICAL CHECK | Same disposition as API-OPEN-24: always use `LOCATION_UNVERIFIED` absent an approved fresh sample; online coordinates are excluded. |
| API-OPEN-34 | OD-9 SELECTED | `EmergencyReport.description` is included in Admin emergency detail, omitted from queue and Passenger responses. No new sensitive-field allowlist entry is added. |

OD-1 through OD-10 are selected in the companion register and reflected here. Remaining endpoint-mapping and verification items are implementation-readiness dependencies, not unrecorded owner choices.

## 8. B7 verification matrix — backend suite 105/105 PASS

The reported full backend test-suite result is **105/105 PASS**. The matrix below remains a requirement-level coverage map: a passing aggregate suite does not mark a row verified unless the cited test exercises that required workflow. Database lock probes alone do not certify production service behavior or API authorization.

### 8.1 Existing test files and coverage found by inspection

`backend/safety/tests/test_b7_concurrency.py` contains the following relevant tests. This is a source inventory, not a pass claim:

- Seat/booking integrity: `test_last_seat_race_has_one_winner_and_no_overbooking`, `test_same_ride_cannot_join_two_pools_concurrently`, `test_booking_races_with_cancellation_without_losing_seat_accounting`, `test_driver_unassign_races_with_passenger_cancellation_without_double_release`.
- Pool/driver/vehicle transitions: `test_vehicle_suspension_races_with_pool_creation_in_global_lock_order`, `test_booking_races_with_vehicle_suspension_without_double_releasing_seats`, `test_accept_timeout_race_serializes_on_pool_and_has_one_terminal_outcome`, `test_booking_races_with_driver_accept_without_partial_pool_state`, `test_concurrent_matching_creates_at_most_one_nonterminal_pool_per_vehicle`.
- Payment and D5: `test_payment_method_change_races_with_paid_marking_under_ride_lock`, `test_prepaid_method_change_serializes_before_paid_marking`, `test_d5_payment_method_change_is_allowed_while_membership_is_unpaid`, `test_d5_payment_method_change_is_rejected_after_membership_is_paid`, `test_pool_for_no_key_update_avoids_composite_payment_fk_deadlock`.
- OTP/login/security counters: `test_otp_fixed_window_limits_are_atomic_under_concurrent_sends`, `test_otp_wrong_attempt_and_single_use_updates_are_atomic`, `test_login_ip_failure_counter_caps_at_twenty`, `test_account_failed_login_counter_caps_at_five`, `test_security_event_mixed_type_upsert_is_atomic_and_deduplicated`.
- Lock/rollback/notification probes: `test_phone_change_races_with_ride_creation_under_user_lock`, `test_user_no_key_update_does_not_deadlock_with_notification_fk_key_share`, `test_s_a_driver_unassign_history_fk_and_driver_suspension_lock_order`, `test_s_b_passenger_cancel_history_fk_and_passenger_suspension_lock_order`, `test_notification_is_invisible_before_commit_and_rolled_back_with_business_transaction`, `test_mid_transaction_failure_rolls_back_status_history_and_membership`, `test_status_change_without_history_is_rejected_by_deferred_trigger`, plus the S-C tests above.
- Proposal schema tests are in `backend/safety/tests/test_emergency_completion_proposals.py`: system closure actor/reason, Passenger confirmation, multiple history/one pending, missing initial action, wrong actor/duplicate terminal, FK/grant checks.

The cited tests exercise database transactions/constraints; the backend suite is reported passing 105/105 at current HEAD. Their presence and aggregate result do not establish complete requirement-level acceptance or endpoint completeness.

| Scenario | Existing evidence in repository | Required acceptance test | Relevant code exists? | Status |
|---|---|---|---|---|
| Passenger suspension vs booking | `test_s_b_passenger_cancel_history_fk_and_passenger_suspension_lock_order` is a lock/FK probe; Admin suspension and booking code exist, but a passing requirement-level result is not mapped here. | Two PostgreSQL connections race suspension with booking; eligibility serialized, no ineligible assignment, exact rollback/history/audit. | Yes | Implemented in code / UNVERIFIED |
| Passenger suspension vs cancellation | Existing passenger cancellation/database tests; suspension orchestration code exists; this concurrency requirement-level result is not mapped here. | Race both orders; membership closes and seats release once; cancellation/suspension outcome follows source state rules. | Yes | Implemented in code / UNVERIFIED |
| Passenger suspension vs driver unassignment | Existing unassign-vs-cancel test does not implement suspension. | Race under Vehicle→User→Pool→Ride; no deadlock, duplicate release, or lost history. | Yes | Implemented in code / UNVERIFIED |
| Passenger suspension vs vehicle suspension | Vehicle suspension vs pool create/booking tests exist; combined-flow requirement-level result is not mapped here. | Race all affected locks with expected allowed state outcome and one audit transaction. | Yes | Implemented in code / UNVERIFIED |
| Passenger account deletion vs booking/cancel/unassign | Deletion service/API code exists; a passing requirement-level result for this race is not mapped here. | Separate-connection races; correct pre-start cancellation/restricted trip handling, no duplicate release, audit/notifications rollback atomically. | Yes | Implemented in code / UNVERIFIED |
| Driver deletion vs acceptance | Existing accept/timeout race is not deletion. | Race deletion request vs accept; OPEN/ACCEPTED/DRIVER_ARRIVED behavior follows source; one outcome, no deadlock. | Yes | Implemented in code / UNVERIFIED |
| Driver deletion vs timeout | Existing accept/timeout race only. | Race deletion vs timeout; assignment/unassignment/history and vehicle exclusion correct. | Yes | Implemented in code / UNVERIFIED |
| Driver deletion vs booking | Deletion workflow code exists; a passing requirement-level result for this race is not mapped here. | Race deletion vs matching/booking; driver/vehicle ineligible after serialized deletion; no partial pool or lost seat. | Yes | Implemented in code / UNVERIFIED |
| Driver deletion vs vehicle suspension | Existing vehicle suspension race does not include deletion. | Three-way interleaving against PostgreSQL with lock-order/deadlock assertion and expected audit/assignment effects. | Yes | Implemented in code / UNVERIFIED |
| Fare 4800 / 7200 and rounding | Three fare formula/rounding tests are included in the reported 105/105 passing suite; accepted-fare snapshot through matching/acceptance remains a separate requirement-level check. | Assert source inputs produce 4800/7200; boundary tests for active passenger count, fixed fare at ACCEPTED, integer floor; never float currency. | Yes | Implemented in code / UNVERIFIED |
| IDOR | API views/routes and ownership checks are present; cross-user acceptance results are not evidenced. | For every resource read/action, cross-user and cross-role IDs return non-disclosing source-required result (404 where required); no mutation on failure. | Yes | Implemented in code / UNVERIFIED |
| Public ADMIN registration rejection | Public registration route exists and validates registration input; ADMIN-role rejection remains unverified. | POST public registration with ADMIN is rejected; no account/challenge created; response does not leak phone/account state. | Yes | Implemented in code / UNVERIFIED |
| API response privacy | Response projection code is present; privacy acceptance results are not evidenced. | Passenger/Driver/Admin matrix tests: no other passenger fare/phone; no gender or exact location outside allowed path; ordinary Admin excludes phone/gender/GPS; terminal coordinates suppressed immediately; restricted responses minimal. | Yes | Implemented in code / UNVERIFIED |
| Role-based access and restricted modes | Authentication middleware and restricted-access permissions are present; mode-matrix acceptance results are not evidenced. | FULL/TRIP_RESOLUTION/RESTORE_ONLY matrix; combined conditions take permission intersection; refresh cannot widen; every request checks current DB status/ownership. | Yes | Implemented in code / UNVERIFIED |
| Notification transaction/visibility | `test_notification_is_invisible_before_commit_and_rolled_back_with_business_transaction`, recipient ownership and FK lock probes exist. | Retain direct database test; add actual service tests for all approved triggers, recipients, privacy, 30-day deletion and rollback. | Yes | Partial DB probes and workflow code; acceptance UNVERIFIED |
| S-A/S-B/S-C locks | Existing S-A/S-B/S-C edge probes and D5 payment races exist. | Retain and extend to real service workflows; multiple connections, both orderings, no deadlocks, correct business state. | Yes | Partial probes and workflow code; full workflow UNVERIFIED |

## 9. Current implementation and readiness report

### Endpoint/workflow implementation and test-suite status

The implementation classification below is based on route/source inspection; the reported backend suite passed 105/105, while endpoint-specific acceptance coverage remains as stated per group. **IMPLEMENTED IN CODE / SUITE PASS, REQUIREMENT COVERAGE INCOMPLETE** means code is present and the reported backend suite passed 105/105; it does not certify every source-locked or selected contract requirement. **PARTIALLY IMPLEMENTED** marks a known incomplete boundary. The owner decisions and contract requirements remain unchanged.

| Endpoint/workflow IDs | Implementation status at HEAD | Verification status |
|---|---|---|
| `AUTH-01` through `AUTH-07`, `AUTH-09` | **IMPLEMENTED IN CODE / SUITE PASS, REQUIREMENT COVERAGE INCOMPLETE:** registration, OTP request/verify, login, refresh/logout, current-user, registration completion | Full auth/security acceptance is outstanding; token scope/replay, cookie/CSRF/Origin and OTP delivery behavior are not certified. |
| `ACC-01` through `ACC-03`, `PROF-01` through `PROF-04` | **IMPLEMENTED IN CODE / SUITE PASS, REQUIREMENT COVERAGE INCOMPLETE:** deletion, restore/lifecycle, profile, phone and gender changes | Race, purpose-bound challenge, and restricted-mode acceptance is outstanding. |
| `VEH-01` through `VEH-03`, `DRV-01` through `DRV-02` | **IMPLEMENTED IN CODE / SUITE PASS, REQUIREMENT COVERAGE INCOMPLETE:** vehicle create/read/update and availability | Permissions, privacy, location eligibility, and lifecycle behavior have complete requirement-specific acceptance is not certified by the aggregate suite result. |
| `LOC-01` through `LOC-03` | **PARTIALLY IMPLEMENTED:** search, reverse-geocode, route-preview handlers and provider adapter exist | Live provider, policy/attribution, cache, rate-limit, fallback and 502/503 behavior are unverified. |
| `RIDE-01` through `RIDE-09`, `PAY-01` through `PAY-02` | **IMPLEMENTED IN CODE / SUITE PASS, REQUIREMENT COVERAGE INCOMPLETE:** ride create/read/cancel/payment, lifecycle, fare and income summary | Fare examples/rounding, privacy, payment races and end-to-end workflows remain outstanding. |
| `POOL-01` through `POOL-06` | **IMPLEMENTED IN CODE / SUITE PASS, REQUIREMENT COVERAGE INCOMPLETE:** assigned/list/detail/member reads, accept, reject and unassign; matching/timeout services are present | B7 and end-to-end matching/assignment behavior remain outstanding. |
| `SAFE-01` through `SAFE-05` | **IMPLEMENTED IN CODE / SUITE PASS, REQUIREMENT COVERAGE INCOMPLETE:** emergency report/detail/resolve, ride resume, proposal create/confirm/withdraw | Privacy, state lifecycle and B7 acceptance remain outstanding. `SAFE-06` is intentionally not implemented. |
| `COMP-01` through `COMP-05`, `COMP-NOTE` | **IMPLEMENTED IN CODE / SUITE PASS, REQUIREMENT COVERAGE INCOMPLETE:** Passenger complaint, Driver notice, Admin review/decision/note | Transition, privacy, audit and evidence lifecycle acceptance remain outstanding. |
| `NOTIF-01` through `NOTIF-02` | **IMPLEMENTED IN CODE / SUITE PASS, REQUIREMENT COVERAGE INCOMPLETE:** recipient inbox and mark-one-read; notification creation appears in workflow code | Producer coverage, transaction visibility, privacy and retention acceptance remain outstanding. |
| `ADMIN-01` through `ADMIN-10`, `ADMIN-SENS-01` | **IMPLEMENTED IN CODE / SUITE PASS, REQUIREMENT COVERAGE INCOMPLETE:** Admin user/vehicle/pool/ride/emergency/complaint/audit and sensitive-access operations | Audit atomicity, authorization, failure auditing and privacy allowlist acceptance remain outstanding. |
| `AUTH-08` public Admin registration | **NOT IMPLEMENTED** as a public endpoint; public Admin registration is prohibited. Administrative provisioning is outside this public API inventory. | Not applicable under this contract. |
| `SAFE-06` Passenger proposal rejection | **NOT IMPLEMENTED**; this action is absent from the approved proposal vocabulary and is intentionally omitted. | Not applicable under this contract. |
| React product screens/API integration and OD-6 foreground polling | **NOT IMPLEMENTED** in the Stage 2 backend commit; the frontend is still a development placeholder. | Frontend gates and integration remain outstanding. |

### Implemented in code; backend suite passed, requirement-specific verification remains incomplete

The committed backend contains routes and implementation code for the in-scope endpoint inventory in Section 5, including auth/OTP/session, account/profile, vehicle/availability, location, ride/pool/payment, safety/complaint, notification, and Admin workflows. Relevant implementation is in `backend/api/urls.py` and the `accounts`, `rides`, `vehicles`, `locations`, `notifications`, `safety`, and `adminops` modules. The matching and pool-acceptance timeout code is also present. The reported backend test suite passed 105/105; this does not establish that every endpoint requirement is implemented correctly or verified.

The models and migrations for accounts, rides, vehicles, notifications, safety, and Admin records are committed, including proposal/action integrity and D5 payment-method enforcement. Schema presence does not establish runtime database migration state or API behavior.

### Partially implemented / outstanding implementation evidence

- Backend workflow code exists, but contract-wide endpoint-by-endpoint acceptance, authorization, privacy, transaction, and provider behavior has not been certified. In particular, OD-4 challenge binding, registration-token restriction and replay behavior; ownership/IDOR and role/restricted-mode enforcement; fare 4800/7200 and rounding; privacy projections and immediate terminal-location suppression; audit-before-disclosure and transaction/notification atomicity; repeated-action behavior; and OD-5 provider fallback/cache/rate-limit/502/503 behavior remain **UNVERIFIED** absent successful requirement-level results.
- The backend code does not include the selected Driver-facing 15-second polling client behavior, React product screens, or frontend API integration.
- Production provider credentials/policy operation, OTP delivery configuration, deployment cookie/CSRF/Origin behavior, cleanup-job scheduling, and runtime-role/database deployment state are not certified by source inspection.
- The focused proposal/action ERD omission is corrected in two reconciled SVGs; complete ERD-to-current-schema alignment remains outstanding.

### Not implemented in this repository scope

- Public `AUTH-08` Admin registration and `SAFE-06` Passenger proposal rejection are intentionally not implemented under this contract.
- React product screens/API integration and the selected foreground polling behavior are absent from the Stage 2 backend commit.

### Technical verification status

- Earlier `python manage.py check` and Python compile checks passed, as reported for this repository state. These checks are not acceptance or production-readiness evidence; no checks were rerun for this documentation task.
- The backend suite is reported **105/105 PASS**. Individual acceptance, PostgreSQL concurrency and privacy/security gates remain outstanding wherever Section 8 lacks mapped requirement-level evidence.
- Passing the aggregate suite does not certify endpoint privacy/security, live provider behavior or full current-head ERD alignment. Requirement-level B7, privacy/security, provider and complete ERD gates remain **OUTSTANDING** wherever evidence is missing.

**Readiness verdict:** The Stage 2 backend implementation is committed in the 39-file backend commit `696bf5b` (`feat: implement Stage 2 backend APIs`). Implementation completeness and production readiness are **NOT CERTIFIED**. The contract remains `REVIEW DRAFT — AWAITING OWNER APPROVAL`; no owner approval evidence is present in this repository review.

## 10. Recommended implementation sequence (not authorization)

1. Review and approve Rev2 while preserving its current draft status until explicit approval evidence exists; keep non-blocking deployment vendor selection at Stage 10.
2. Complete the remaining ERD-to-schema reconciliation without replacing original images; retain the 105/105 suite result and close any B7 matrix requirements that still lack mapped workflow evidence.
3. Audit the committed Stage 2 services and endpoints against the approved contract, close any implementation gaps, and add/complete acceptance tests for each workflow.
4. Verify IDOR, privacy, OTP, refresh, CSRF, restricted-session behavior, provider paths, audit atomicity, and production configuration.
5. Complete frontend UX gates and integration only after UX-4 and API contract approval; run Stage 5 acceptance.

This sequence follows the source roadmap; it does not authorize implementation.

## 11. Change summary from Rev1 to Rev2

| Change | Source / evidence |
|---|---|
| Verified actual authority addenda by document contents despite filename differences; corrected Rev1's authority labels to Rev5 and Stage 1 Rev2 controlling closures. | Master Rev5 closure; Stage 1 Rev2 closure; UI/UX Section 22. |
| Documented Rev1 paths relative to `/api/v1`; no endpoint route was renamed. OD-3 specifically retains the Rev1 refresh/logout paths. | Existing API mounting convention and selected OD-3. |
| Resolved A1 notification types/recipients/transactions and incorporated OD-8 list plus mark-one-read; restricted notification access remains prohibited. | Master A1; Stage 1 B1; current `Notification` model/migration; selected OD-8. |
| Resolved A2 complaint state transitions, `admin_message` visibility, separate Admin-only decision/internal notes, and no review-start audit action. | Master A2; UI/UX §22.4; current `DriverComplaint` model. |
| Resolved A3 membership close/release rule and kept history. | Master A3; Stage 1 T3/T13 closure. |
| Resolved A4 typed incident references and audit-before-disclosure; carried forward approved target/field allowlist. | Master A4; UI/UX §§18.2/22.2; current `AdminAuditLog`; prior explicit owner-approved field scope. |
| Added OTP fixed-window boundaries and canonical-purpose binding; applied selected opaque operation-handle/no-enumeration behavior and verifier-only AUTH-03 sequencing with domain-command mutation. Registration PHONE_VERIFICATION completion is resolved through owner-approved AUTH-09. | Master A7; Stage 1 B5; `OtpChallenge` uniqueness and `RateLimitCounter`; OD-4 and registration owner decision. |
| Resolved A8 restricted actions, permission intersection and restore-does-not-reactivate-suspension. | Master A8; prior owner-approved restricted access decisions. |
| Added source-backed exact fare examples 4800/7200 and floor/integer-poisha rule; marked calculator/tests absent. | Master §8 and §18; Stage 1 fare constraints/traceability; current `PoolMembership`; no API/service found. |
| Added one-time online coordinate boundaries and explicitly barred its use for completion evidence; source-resolved Phase 1 completion to `LOCATION_UNVERIFIED` because Stage 1 has no approved fresh sample source. | Prior explicit owner-approved Stage 2 decision; Stage 1 has no persistent driver location model or approved fresh completion sample. |
| Removed unsupported Driver income-summary date filters and analytics, retaining only collected and pending totals grouped by payment method; added a representative semantic payload. | Master §8; UI/UX income-summary limitation; current `PoolMembership` payment fields. |
| Removed Rev1 `SAFE-06 reject` because no Passenger rejection action exists in the approved proposal vocabulary; retained Driver withdrawal and system closure. | Prior approved proposal statuses/action types and current proposal checks/triggers. |
| Updated the current repository crosswalk and corrected the Emergency Completion Proposal/Action omission in the relevant reconciled diagrams. | Current models/migrations and the two focused reconciled SVGs; full ERD reconciliation remains outstanding. |
| Updated B7 execution status to the reported 105/105 passing backend suite while retaining requirement-level gaps where coverage evidence is not mapped. | Master B7; Stage 1 B7; current test result supplied for this review. |
| Kept wire-format uncertainty separate from owner decisions in Section 5.6; resolved the phone/gender challenge mapping from schema/source and removed additional OD labels that were not part of the agreed set. | Controlling sources, current schema, prior explicit owner decisions. |
| Reflected selections OD-1 through OD-10: response/status envelope, string IDs/cursors/UTC timestamps, refresh-cookie path, OTP operation-handle and verifier-only split, location access/format/failure mapping, proposed 15-second Driver polling, ComplaintNote route, mark-one-read notification behavior, Admin projection/target scope, and same-actor replay response. | Owner instruction in this review; each selection remains subordinate to source-locked behavior and is recorded in the companion register. |
| Added `COMP-NOTE` using existing `ComplaintNote` fields and added the selected `NOTIF-02` response semantics; no migration identified. | Selected OD-7/OD-8 decisions; current `ComplaintNote` and `Notification.read_at` models. |
| Added examples/dispositions for inherited public Rev1 endpoints and the AUTH-09/COMP-NOTE additions; SAFE-06 remains omitted. Resolved endpoint behavior from existing authority/schema and documented proposed wire conventions; added the ADMIN-SENS-01 request/response serialization under OD-9. | Existing authority references in Sections 1-3, Rev1 endpoint inventory, current models/schema, and selected Owner Decisions OD-1 to OD-10. |
| Replaced the former registration-command dependency with owner-approved `AUTH-09 POST /auth/registration/complete/`; recorded its five-minute registration token, one-route scope, atomic phone verification, and first-success-only normal session behavior. | Owner decision; existing `OtpChallenge` and `UserAccount.phone_verified_at` schema. |

| Completed ADMIN-SENS-01 request/response serialization using OD-9 target/field/audit restrictions and existing `UserAccount` nullable fields; added no owner decision or schema change. | OD-9; Master Rev5 sensitive-access typed-reference/audit rules; existing `AdminAuditLog` and `UserAccount` schema. |
| Updated repository-state reporting to HEAD `6ce198c`, distinguished the backend implementation commit `696bf5b`, and recorded the reported 105/105 passing backend suite while retaining uncertified gates. | `git rev-parse HEAD`, committed repository history, supplied verification status. |
| Clarified that the Stage 2 implementation commit contains 39 backend files, classified endpoint groups as implemented, partial, or intentionally absent, and distinguished suite pass from requirement-specific verification. | Implementation commit history and supplied 105/105 test result. |

## 12. Approval record

| Item | Status |
|---|---|
| API Contract Rev2 | REVIEW DRAFT — AWAITING OWNER APPROVAL |
| Owner approval | Pending |
| Implementation authorization | Not granted |
| Stage 2 backend implementation | 39 backend files committed at `696bf5b`; completeness and production readiness not certified |
| Stage 3 implementation | Not started by this review |

**End of Rev2 review draft.**

## 13. Historical audit addendum - 5 December 2026

### Verdict: NOT READY

This is the historical verdict from the earlier audit pass. Its source findings remain useful, but status, owner selections, endpoint examples, and the registration route are superseded by the current dispositions in Sections 17 and 18. The contract still awaits owner approval; technical readiness is not claimed.

### Critical inconsistencies and corrections made in Rev2

| Correction | Source/reference | Disposition in Rev2 |
|---|---|---|
| Replace invalid OTP purpose `REGISTRATION` with the actual `PHONE_VERIFICATION` enum; do not claim OTP length is six digits. | `accounts.OtpChallenge.Purpose`; `backend/accounts/models.py`; Master §3. | Corrected in §§3.2, 5.1 and 6.3. |
| Describe active OTP uniqueness accurately: the partial unique predicate checks null invalidation/consumption markers, not expiry time; expired challenges must be invalidated before replacement. | `accounts.OtpChallenge` model and migration unique constraint. | Corrected in §§3.2 and 6. |
| Define one canonical external OTP verifier and keep PROF-03 from re-verifying; the registration completion command was unresolved at that review point. | Master Section 3 OTP/phone-change rules; Stage 1 OtpChallenge; Rev1 AUTH-02/AUTH-03/PROF-03; later owner decision. | Earlier verifier split corrected in Sections 3.2, 5, 5.1, 7; registration command subsequently resolved as AUTH-09 in Section 18. |
| Correct Rev1's 2 km 4800-poisha sample with zero discount; 4800 requires the 20% pool discount from a 6000 subtotal. | Master §8 fares and golden examples; Stage 1 fare fields/checks. | Corrected in §5.1; formula/examples retained in §3.3. |
| Add required complaint category to COMP-01; keep audit `reason` distinct from `decision_note`. | Stage 1 `DriverComplaint.category`/`ck_c1_decision_state`; Master §§12–13/A2; UI/UX §22. | Corrected in §5.1. |
| Remove unsupported `proposal_reason` from SAFE-04 and omit Passenger rejection endpoint SAFE-06. | Stage 1 proposal fields/checks; approved proposal status/action vocabulary; prior owner decisions. | Corrected in §§3.4 and 5. |
| Add online eligibility coordinates to DRV-01 and prohibit reuse as completion evidence; resolve current Phase 1 completion fallback. | Prior owner-approved one-time sample decision; Master completion rule; Stage 1 model has no qualifying fresh sample source. | Corrected in §§5.1, 5.2 and 7: `LOCATION_UNVERIFIED`, never block completion; online sample excluded. |
| Add `grace_started_at` to account deletion response and calculate the 15-day deadline from actual grace start after qualifying trips resolve. | Master §14 deletion/grace; `UserAccount.grace_started_at`; prior owner-approved response clarification. | Corrected in §5.1. |
| Correct fare/payment mapping from RideRequest to PoolMembership. | `rides.PoolMembership` model/migration and live catalog. | Corrected in §§5.1 and 6.3. |
| Correct sensitive-access request omission: include one directly involved target and one approved field; restrict NULL typed references to pre-validation `FAILED`, not identified-incident `DENIED`. | Master §13/A4; Stage 1 `AdminAuditLog` check; prior owner-approved field scope. | Corrected in §§3.4 and 5.1. |
| Add full source privacy visibility rules omitted from initial Rev2. | Master §9; UI/UX privacy matrix and Section 22. | Added to §3.4. |
| Add restricted-session action/mode behavior and refresh/logout checks from the source and prior owner-approved decisions. | Master §§3, 14/A8; Stage 1 `token_version`; prior owner-approved restricted-session decisions. | Added to §3.2; remaining request/response fields remain open. |

### Source decisions, owner decisions, and technical gates

Section 7 disposes each Rev1 Section 24 item. Source-resolvable semantics are recorded there and in §5.2. The selected OD-1 through OD-10 decisions are reflected and summarized in [the companion Owner Decision Register](CholoShare_03_Stage_2_Owner_Decision_Register_Rev2.md); the contract itself remains unapproved. Current Phase 1 completion is source-resolved to `LOCATION_UNVERIFIED` absent an approved fresh sample; no new completion-location source is proposed. Technical and implementation verification gates are listed in §15 below.

### Database and ERD discrepancies

- **SCHEMA-VERIFIED:** Actual PostgreSQL 16.16 contains the applied proposal/action migrations, checks, unique constraints, FKs, and triggers; the audit did not test their behavior.
- **ERD GAP:** The seven reconciled SVG panels do not show `EmergencyCompletionProposal` or `EmergencyCompletionProposalAction`, although both tables are present in the current database. Do not alter ERDs without approval; full ERD alignment remains UNVERIFIED.
- **NO MIGRATION PROPOSED:** This audit found API mapping gaps and an absent completion-location data source, but it does not authorize schema changes. Any schema decision for fresh completion evidence requires owner review.

### B7 conclusion

Existing database test source covers last-seat/booking races, matching uniqueness, several vehicle/pool/driver transitions, D5/payment races, OTP/security counters, S-A/S-B/S-C lock probes, transaction rollback/notification visibility, and proposal constraints. **None were executed for this audit.** Passenger suspension/deletion orchestration, Driver deletion races, 4800/7200 service fare calculations, IDOR, public ADMIN registration rejection, response privacy, and role/restricted-session API checks remain NOT IMPLEMENTED or UNVERIFIED because their services/endpoints do not exist.

### Final deliverable checklist

- [x] Authority hierarchy and source status checked by document contents.
- [x] Rev1 Section 24 decisions individually disposed in §7.
- [x] Route inventory and endpoint-specific corrections recorded in §§5 and 5.1.
- [x] Model/migration/live-schema crosswalk updated in §6.
- [x] B7 existing-test inventory separated from future service/API tests in §8.
- [x] Proposal-table ERD discrepancy recorded; diagrams left unchanged.
- [x] JWT, cookie/CSRF, OTP, role/restricted-session, privacy and Admin audit rules checked.
- [x] Rev1 remains unchanged; no application, migration, ERD or database edits made.
- [ ] Exact request/response schemas and remaining owner decisions approved.
- [ ] Stage 2 API Contract approved by owner.

**Historical owner action (superseded):** OD-1 through OD-10 were selected and recorded. The additional candidate items then listed for review were not owner decisions and are superseded by the source/schema dispositions in current Section 5.6. This document does not approve the contract or authorize implementation.

## 14. Owner decision resolution pass — 5 December 2026

This section records the Rev1 Section 24 disposition as of the prior review pass. The OD-1 through OD-10 selections and later contract resolutions in Section 18 supersede any conflicting historical wording here. Rev1 remains unchanged.

### Source-resolvable decisions

The business semantics below are determined by the authority documents, prior explicit owner decisions, or the verified Stage 1 schema. They are reflected in Sections 5.2 and 7. The exact wire representation remains open only where listed in Section 5.6.

- JWT `token_version` validation on every authenticated request and refresh-token revocation at invalidation.
- Development-only OTP delivery sink; OTPs are never returned in production responses or written to production logs. Approved challenge purposes, expiry/attempt limits, resend invalidation, phone/IP limits, and state-marker uniqueness remain as specified in the authority/schema crosswalk. The enrollment/no-enumeration response protocol remains OD-4.
- Gender change: Passenger only; current-password check, `FEMALE`/`MALE`, phone OTP, 30-day cooldown, and no active ride.
- Driver Online: client permission gate, one coordinate sample, range validation, eligibility-only use, discard after validation; no server claim that browser permission or coordinate authenticity was proven.
- Zone snap over 750m is rejected; candidate-pool search remains internal; assignment has the approved five-minute server deadline and notification; fare inputs/formula and 4800/7200 examples remain source-defined.
- A8 restricted access uses the approved mode matrix and permission intersection. Restricted sessions have no notification access, refresh cannot widen access, and each request rechecks state/ownership.
- Emergency completion proposal lifecycle, action vocabulary, one-pending-per-ride rule, Passenger confirmation, Driver withdrawal, system closure reason, retained history, and no expiry are fixed by prior explicit owner decisions and Stage 1 schema. API implementation is present in the current repository; the reported 105/105 backend suite passed, while any requirement-level acceptance gap remains outstanding.
- Complaint transitions and Admin-only decision semantics are source-resolved. `ComplaintNote` is Admin-only; `internal_notes` remains unused; evidence is retained while unresolved and follows the approved post-resolution retention/deletion policy without an invented duration. OD-7 selects the separate create-only route for unresolved complaints only.
- The approved notification types, recipients, reference fields, transactional insertion/visibility, 30-day retention, and restricted-session denial are source-resolved. OD-8 selects recipient-owned list and mark-one-read only; no read-all or unread-count API.
- Admin sensitive access is one directly involved target and one typed incident reference, with non-empty reason, one individually requested field (`phone` or `gender`), audit before disclosure, and no GPS/password/OTP/token/unrelated data. OD-9 selects the source-listed ordinary projection and emergency-description/target details; wire serialization choices are specified in Section 5.6.
- Driver income summary is limited to backend-calculated collected and pending totals grouped by `CASH`, `BKASH`, and `NAGAD`; no dates, ledger, counts, wallet, payout, forecast, commissions, or KPI. The representative semantic payload appears in §5.2.
- With no approved fresh completion sample source in Stage 1, Phase 1 completion is `LOCATION_UNVERIFIED`, completion is never blocked by the flag, and the online eligibility coordinate is excluded. No new location source or schema is introduced by this draft.

### Owner-selected API decisions

OD-1 through OD-10 are selected as shown in the companion Owner Decision Register and Section 18. Their selection does not approve the overall API Contract Rev2. The owner-approved `AUTH-09 POST /auth/registration/complete/` resolves the registration command/authentication context. Rev2 remains REVIEW DRAFT — AWAITING OWNER APPROVAL; source-defined authentication, privacy, ownership, state, retention, transaction and error rules remain controlling.

### Source-resolved contract additions

Section 5.2 specifies source-backed endpoint semantics and the selected response-envelope, ID, timestamp, cursor, location, notification-read and ComplaintNote conventions. Remaining endpoint-specific fields not defined by a source or owner selection remain clearly proposed; no new business field or retention rule is implied.

## 15. Remaining technical verification checklist

These are execution or implementation gates, not owner policy choices. They remain outstanding and must not be represented as passed based on source presence or this document update.

1. **B7 database concurrency:** The backend test suite is reported **105/105 PASS**. B7 certification remains **OUTSTANDING** for any matrix requirement without mapped passing service/API evidence, including required PostgreSQL 16 separate-connection interleavings and both race orderings.
2. **B7 service/API scenarios:** Keep any unrepresented Passenger/Driver suspension or deletion races, cancellation, unassignment, booking/matching, rollback/history/audit/notification atomicity, lock-order, and deadlock requirements outstanding until direct workflow evidence is mapped in the matrix.
3. **Fare:** Formula and rounding tests are included in the reported 105/105 suite. Accepted-fare snapshot through matching/acceptance, the remaining active-count boundaries, integer-poisha storage in the workflow, and payment-method/D5 race evidence remain open wherever not directly mapped.
4. **Authorization/privacy:** Test IDOR for every object route, public rejection of `ADMIN` registration, role/object ownership, FULL/TRIP_RESOLUTION/RESTORE_ONLY permission intersection and refresh/logout behavior, no restricted notifications, ordinary Admin field allowlist, terminal coordinate suppression, and passenger/driver response privacy.
5. **Authentication:** Verify challenge creation/resend/verification atomicity and enumeration protection against the approved OD-4 contract; token-version checks on every authenticated request; refresh revocation; cookie/CSRF behavior after OD-3; and development/production OTP sink/log separation.
6. **Transactions and audit:** Verify status/history/audit and notification insertion in one transaction; rollback on audit/provider/business failure as the approved endpoint contract requires; rematching only after commit; actor/typed-reference checks; and proposal projection/action-history constraints.
7. **Provider paths:** Verify explicit-submit geocoding, 24-hour normalized cache, attribution/provider terms, rate limiting, reverse-geocode fallback, authenticated Passenger/Driver access, GeoJSON route geometry, and selected 502/503 mappings. No numeric rate limit is inferred here.
8. **Schema/ERD alignment:** The focused Emergency Completion Proposal/Action omission is corrected in the reconciled overview and Safety/Emergency SVGs. Full reconciliation of every ERD relationship against migrations and the live schema remains outstanding.
9. **Complete endpoint examples:** Sections 5.3 and 5.5 contain examples/dispositions for inherited public Rev1 endpoints and owner-approved AUTH-09/COMP-NOTE additions. AUTH-08 is not public; SAFE-06 is intentionally omitted. SAFE-03, COMP-04 and RIDE-04 reflect source-resolved behavior. ADMIN-SENS-01 now has an explicit minimal request/response schema in Section 5.5 consistent with OD-9 and existing schema. These are contract-review items, not technical pass claims.
10. **Frontend gates:** UX-1 through UX-4 approval/review must precede UX-5. This contract review does not implement or certify frontend behavior.

The reported backend test-suite result is **105/105 PASS**. This documentation update ran no tests and made no database changes. Requirement-level B7 coverage remains outstanding wherever the matrix lacks direct passing workflow evidence; privacy/security, provider verification, and full ERD reconciliation also remain outstanding.

## 16. Updated readiness report

**Contract status: REVIEW DRAFT — AWAITING OWNER APPROVAL. Overall implementation readiness: NOT READY.**

- **Owner decisions:** OD-1 through OD-10 are selected in the register and reflected in the draft. The registration completion route is `AUTH-09 POST /auth/registration/complete/`; Rev1 remains unchanged.
- **Contract completeness:** Sections 5.3 and 5.5 contain examples/dispositions for inherited public Rev1 endpoints plus AUTH-09 and COMP-NOTE; AUTH-08 is not public and SAFE-06 is omitted. SAFE-03, COMP-04 and RIDE-04 are source-resolved. ADMIN-SENS-01 uses the minimal OD-9 request/response schema in Section 5.5. Examples do not imply approval.
- **Implementation state:** Stage 2 backend APIs and services are committed in the 39-file backend commit `696bf5b`; the current repository HEAD recorded in the crosswalk is `6ce198c`. A React + Vite Phase 1 frontend with Passenger, Driver, and Admin screens and API integration exists. It is not a Phase 2 implementation: flexible service area, route-overlap matching, assignment-scoped GPS, individualized ETA, and the source-defined Phase 1 gaps listed in §19.5 remain incomplete. Route/service or UI presence does not certify requirement completeness, production readiness, or full workflow verification.
- **Technical status:** The reported backend suite passed **105/105**. Requirement-level B7 gaps remain open where the matrix has no direct passing workflow evidence; API/privacy/security, provider verification, and full ERD reconciliation also remain outstanding. This documentation update ran no tests and made no database changes.
- **Approval boundary:** Rev2 remains REVIEW DRAFT - AWAITING OWNER APPROVAL and does not grant implementation authorization. No owner decisions beyond OD-1 through OD-10 are introduced; those ten selections are recorded. The separate technical verification gates remain outstanding.

### Current deliverables

- API Contract Rev2 draft: this document, still dependent on the unchanged Rev1 baseline.
- Owner Decision Register: [CholoShare_03_Stage_2_Owner_Decision_Register_Rev2.md](CholoShare_03_Stage_2_Owner_Decision_Register_Rev2.md).
- Technical verification checklist: §15 above.
- Readiness report: this section.

**Final disposition:** Rev2 remains REVIEW DRAFT — AWAITING OWNER APPROVAL. OD-1 through OD-10 remain selected decisions. The 39-file Stage 2 backend implementation is committed at `696bf5b`, but implementation completeness and production readiness are not certified. The backend suite is reported 105/105 PASS. Requirement-level B7 gaps, acceptance coverage not represented by passing tests, privacy/security verification, provider verification, and full ERD reconciliation remain outstanding where evidence is missing. This document does not approve the contract or certify technical readiness.

## 17. Owner decision addendum — registration completion and example priority (5 December 2026)

This addendum records the owner's decisions for the `PHONE_VERIFICATION` registration flow. Section 18 is the controlling current disposition for OD-1 through OD-10 and supersedes older OPEN/dependency wording in Sections 13 through 17. Rev1 and controlling authority documents remain unchanged.

- `AUTH-03` verifies and consumes `PHONE_VERIFICATION`, then issues a registration-scoped token with a five-minute lifetime.
- The token is transported as `Authorization: Bearer <registration_token>` and authorizes only `AUTH-09 POST /auth/registration/complete/`. Normal JWT authentication and every other endpoint reject it.
- `AUTH-09` validates the token subject, challenge ID, challenge owner, purpose, consumed state, and expiry, then atomically applies phone verification.
- Only the first request that changes `phone_verified_at` from NULL may receive the normal access token and refresh cookie. Replays do not repeat the state change or issue another session.
- `PROF-02` performs phone-change eligibility validation only. `AUTH-02` is the canonical challenge-creation endpoint; do not duplicate challenge creation or OTP verification.
- **Schema review:** existing `OtpChallenge.consumed_at`, `OtpChallenge.user`, `OtpChallenge.purpose`, and `UserAccount.phone_verified_at` support the specified command checks and at-most-once completion/session issuance when the API transaction conditionally changes `phone_verified_at` from NULL. No unused-proof field or other schema change is proposed. `consumed_at` alone is not the completion replay guard. The database does not itself enforce immutability of `phone_verified_at`; the endpoint must enforce the conditional update.
- Sections 5.3 and 5.5 contain examples/dispositions for inherited public Rev1 endpoints and selected additions. AUTH-08 is not public; SAFE-06 is omitted. The former additional OD labels are removed; ADMIN-SENS-01 serialization is specified in Section 5.5 without adding an owner decision. None implies implementation authorization.

**Status remains:** API Contract Rev2 is REVIEW DRAFT — AWAITING OWNER APPROVAL. This addendum does not authorize implementation or certify technical verification.

## 18. Owner selections OD-1 through OD-10 — recorded 5 December 2026

This section records the controlling owner selections OD-1 through OD-10, reflected in Sections 3-7 and 16. These selections resolve the ten listed owner decisions but do not constitute approval of API Contract Rev2 or implementation authorization. This section supersedes historical status/dependency wording for these items. The companion register records the same ten selections. Section 5.6 gives the source/schema dispositions and the ADMIN-SENS-01 serialization; neither creates an additional owner decision. Source-locked requirements and the separately owner-approved AUTH-09 decision remain distinct.

| Decision | Selected behavior reflected in Rev2 |
|---|---|
| OD-1 | Common `{data, meta}` success envelope and sanitized error envelope; selected common status conventions, preserving source-defined 401/403/404/409. |
| OD-2 | Decimal-string JSON IDs; cursor pagination with stable `(created_at DESC, id DESC)` where supported; UTC RFC 3339 timestamps with `Z`; no invented page-size maximum. |
| OD-3 | Preserve Rev1 refresh/logout paths; refresh cookie path `/api/v1/auth/`; preserve Secure, HttpOnly, SameSite=Lax and CSRF/Origin protections. Cookie name remains implementation-configured. |
| OD-4 | Opaque operation handle with identical eligible/ineligible response shape and no placeholder challenge. AUTH-03 verifies and consumes; authenticated purpose-bound domain commands apply changes using the consumed owner-bound challenge. PROF-03 does not re-verify. For registration only, AUTH-03 issues the five-minute registration-scoped token and AUTH-09 completes registration. |
| OD-5 | Authenticated Passenger/Driver location access; route preview returns distance and GeoJSON geometry; temporary provider outage is 503; invalid/upstream response is 502; valid reverse-geocode no-address result preserves coordinates and returns blank address. |
| OD-6 | Poll assigned pools and notification list while Driver is online. Fifteen seconds is a proposed implementation interval, not a source-defined business rule and does not extend the server deadline. |
| OD-7 | Separate Admin-only, create-only ComplaintNote endpoint; only before complaint resolution; no API edit/delete or post-resolution note creation. Existing evidence-retention policy remains unchanged. |
| OD-8 | Recipient-owned notification list and mark-one-read only; no read-all or unread-count endpoint; restricted sessions receive no notification access. |
| OD-9 | Use the source-listed ordinary Admin operational projection; emergency description is available in Admin emergency detail, not queue or Passenger response; sensitive access targets directly involved users and requests one field (phone or gender) with the required typed incident, reason, and audit-before-disclosure. |
| OD-10 | Same-actor repeat of an already-applied action returns HTTP 200 with the current safe representation and no repeated side effects; competing source-defined transitions retain 409. |

**Registration completion:** `AUTH-03` consumes the `PHONE_VERIFICATION` challenge, then issues a five-minute registration-scoped token. Send it as `Authorization: Bearer <registration_token>` only to `AUTH-09 POST /auth/registration/complete/`. The token is rejected by normal JWT authentication and all other endpoints. AUTH-09 validates subject, challenge ID, owner, purpose, consumed state, and expiry; atomically changes `phone_verified_at` from NULL; and issues the normal access token and refresh cookie only in the first successful response. A replay neither repeats state changes nor issues another session. Existing schema fields support this application-level guard; no new proof field or schema change is authorized. This resolves the former route/auth-context dependency without changing Rev1.

**Additional owner decisions:** None. OD-1 through OD-10 are the ten recorded owner selections; they do not by themselves approve API Contract Rev2. ADMIN-SENS-01 now has explicit request/response serialization consistent with OD-9 and existing schema; this specifies the contract without adding a business-rule decision.

**Current status and verification:** API Contract Rev2 is **REVIEW DRAFT — AWAITING OWNER APPROVAL**. Implementation authorization is not granted. The backend test suite is reported **105/105 PASS**; requirement-specific B7 gaps, privacy/security verification, provider verification, and full ERD reconciliation remain outstanding wherever evidence is missing. The review performed document-level checks only; no application tests, migrations, or database writes were performed. Original ERD PNGs, Rev1, and all controlling authority documents remain unchanged.

## 19. Phase 1 completion gaps and Phase 2/API/service-area proposal — OWNER REVIEW ONLY

**This section is a proposal, not an approved contract or implementation authorization.** It does not change OD-1 through OD-10, the Rev5 Master Requirements closure, the Stage 1 closure, or any locked business rule. Until the owner approves the applicable contract revision and implementation authorization, existing Phase 1 contract scope remains in force and Phase 2 endpoints must not be exposed.

### 19.1 Source-locked Phase 2 behavior to carry into the next contract revision

| Capability | Controlling behavior |
|---|---|
| Service area | Phase 2 replaces the temporary three-zone corridor with an Admin-managed GeoJSON `Polygon` or `MultiPolygon`; validate points with Shapely, not PostGIS. Configure and verify the real Dhaka boundary before deployment; never infer or guess it. |
| Flexible matching | Use OSRM road-route geometry; same-direction shared corridor is 250 m; shared length is at least 60% of the shorter route versus the Pool's combined route; each existing passenger's added road distance must be both no more than 20% and no more than 3,000 m. Preserve the 5-minute `queued_at` span and no maximum waiting age. The Phase 1 zone matcher is never a fallback. |
| Ride distance/fare | OSRM road distance becomes the immutable `distance_m` input to the existing pure fare function. Fare constants, integer rounding, and fare snapshots do not change. A routing failure on a new request returns 503 and creates no ride. Waiting requests remain REQUESTED and are retried after the initial attempt plus at most two short exponential-backoff retries. |
| First-driver selection | Use the one-time online location snapshot only for the first passenger when no Pool exists; maximum snapshot age 2 minutes, maximum pickup distance 5 km, at most the 3 nearest eligible Drivers. Delete a snapshot when used, when the Driver goes offline, or at 2 minutes. Do not continuously track a Driver merely for being online. |
| Assigned-trip GPS | Require location permission to go online. Track only assigned active rides, with updates every 5 seconds and 5-decimal coordinate precision. Store latest operational position, server timestamp, and accuracy metadata. Reject invalid, stale, or out-of-order updates. An offline Driver may update an owned ACCEPTED, DRIVER_ARRIVED, STARTED, or INTERRUPTED Pool; no other offline location update is accepted. |
| Location privacy/retention | A Passenger sees only the assigned Driver's location for that Passenger's own ride from ACCEPTED until terminal status. Co-passengers never see one another's exact location. Admin has no default live GPS access; incident access follows an approved reason/audit policy. Delete precise GPS history and exact pickup/destination coordinates and addresses within 24 hours after trip end, subject only to exact evidence necessary for an unresolved complaint or emergency. |
| ETA | Compute individualized pickup ETA from ACCEPTED until arrival; do not show it while MATCHED or after arrival. Compute destination ETA only while STARTED; hide it while INTERRUPTED and terminal, and recalculate after resume. Use OSRM, order stops by a valid route-optimizer waypoint order, and use one multi-waypoint call per Pool update where possible. Recalculate no more often than every 15 seconds; cached ETA is current for at most 30 seconds; then show unavailable/stale. Round to a whole minute without smoothing material changes. Never present a fake or stale ETA as current. |
| Completion review | At completion, show the Admin review flag when the latest valid Driver location is more than 500 m from the Passenger destination; otherwise use LOCATION_UNVERIFIED when no sufficiently fresh valid sample exists. This never blocks completion or automatically accuses/suspends anyone. |

These behaviors are already finalized by Product Requirements Rev5 and the approved UI/UX/Figma Phase 2 sections. They are transcribed here to make the next API contract implementable; they are not new owner decisions.

### 19.2 Service-area specification proposal

1. **Coverage requested:** the union of the complete current legal administrative boundaries of Dhaka North City Corporation (DNCC) and Dhaka South City Corporation (DSCC), including all areas represented in the approved current boundary source. Do not include areas outside either corporation, use a convex hull, add a buffer, or substitute the Phase 1 Banani–Mohakhali–Gulshan 1 corridor.
2. **Artifact:** one owner-approved, versioned GeoJSON `MultiPolygon` (or `Polygon` when topologically valid), RFC 7946 WGS 84 longitude/latitude coordinate order. Preserve separate components, holes, and the original source artifact. Record source authority, dataset/version/effective date, retrieval date, checksum, and the Admin who activates it. Validate geometry and coordinate ranges before activation with Shapely.
3. **Request checks:** validate both submitted pickup and destination coordinates against the active boundary on the server. The active boundary is authoritative; the client cannot assert an area or bypass point-in-polygon validation. Return field-specific validation errors and create no ride for an out-of-area endpoint. Routing and matching must use the same active boundary version for a request.
4. **Admin management:** candidate workflow is read the active version, upload/submit a new version as a draft, inspect validation results, then activate it with a non-empty reason and an audit record. Never overwrite the active geometry in place. Geometry upload, validation, activation permissions, audit projection, and exact request/response fields remain proposed wire/schema details until the owner approves the next contract revision.
5. **Change semantics needing a decision:** whether a boundary point counts as inside; whether an activation affects only new requests or also already queued REQUESTED rides; and how a ride/pool behaves if a later boundary version no longer covers its endpoints. The safer proposal is to apply a newly activated version to new requests and future matching eligibility only, preserving created ride and fare snapshots, while allowing already assigned trips to resolve. This recommendation is not selected.

**Boundary data is not yet available in the repository.** No machine-readable, current, owner-certified union of the two corporation boundaries was found. Do not code a polygon from a PDF, ward-name list, approximate map, or third-party boundary without owner approval and verification. The owner must provide or approve the exact official artifact and version before the service area can be configured or certified.

### 19.3 Candidate Phase 2 API and data surface — proposed wire contract

Names below are candidate routes only; they are not public API commitments. They preserve the existing `/api/v1` prefix, OD-1 response envelope, role/ownership checks, and source-locked behavior.

| Candidate API surface | Purpose and access boundary |
|---|---|
| Existing `POST /rides/` | Keep coordinate-based pickup/destination input. In Phase 2, obtain road route/distance server-side, validate both points against the active area, snapshot route distance for fare, and create no ride if required routing fails. The client never submits an authoritative fare or distance. |
| `GET /locations/service-area/` | Return safe active-area version metadata needed by Passenger/Driver maps; do not expose Admin-only draft/audit data. |
| `GET /admin/service-area/versions/`, `POST /admin/service-area/versions/`, `POST /admin/service-area/versions/{id}/activate/` | Candidate Admin-only version/list/submit/activate operations. Activation must validate the candidate, require a reason, and atomically record the configuration change and audit. Exact schema/action enum requires approval. |
| Existing `POST /driver/availability/online/` | Capture the approved one-time location snapshot as part of going online; the backend enforces the 2-minute/5-km/three-nearest limits. Delete the snapshot under the approved lifecycle. Do not expose or retain it as continuous tracking. |
| Candidate `POST /pools/{pool_id}/location/` | Driver-only location update for the Driver's own active assigned Pool, including permitted scope-limited trip resolution. Server validates assignment state and sample ordering/freshness; records server time and accuracy; applies retention. |
| Candidate `GET /rides/{ride_id}/tracking/` | Passenger-only projection for that Passenger's own assigned ride; return the assigned Driver's latest permitted location and status-appropriate ETA only. Hide co-passenger coordinates and suppress location/ETA immediately at terminal state. |
| Candidate Admin incident location read | Separate or extend the sensitive-access path only after the owner approves exact incident references, eligible subjects, current-versus-history fields, response projection, and audit/schema treatment. Default Admin ride/pool views remain without GPS. |

Candidate persistence work includes an Admin-managed service-area version, ephemeral online-driver snapshot, assignment-scoped operational GPS/history with the approved deletion/hold lifecycle, and a server-calculated road-route/distance snapshot needed by Phase 2 matching and fare. Exact tables/columns, indexes, ownership constraints, audit enum changes, migrations, and reconciled ERD updates belong in the reviewed Phase 2 schema/API revision; none are authorized by this proposal alone.

#### Candidate request/response shapes for owner review

All examples in this subsection are **PROPOSED WIRE** only. They are provided so the owner can approve or correct a coherent API surface before implementation; they do not authorize these fields or routes.

**Service-area read and Admin versioning:**

```http
GET /api/v1/locations/service-area/
```

```json
{"data":{"version":"<version-id>","geometry":{"type":"MultiPolygon","coordinates":[]},"effective_at":"<UTC RFC 3339 timestamp>"},"meta":{}}
```

```http
POST /api/v1/admin/service-area/versions/
```

```json
{"geometry":{"type":"MultiPolygon","coordinates":[]},"source_name":"<official source>","source_version":"<edition>","effective_date":"<source effective date>"}
```

Candidate create behavior: validate GeoJSON and report validity without activating it. A separate `POST /api/v1/admin/service-area/versions/{id}/activate/` request contains `{"reason":"<non-empty reason>"}` and activates a validated version with an audited result. Exact list/detail projections, geometry size limits, and whether validation failures are persisted remain for owner review.

**Driver GPS update:**

```http
POST /api/v1/pools/{pool_id}/location/
```

```json
{"latitude":23.7,"longitude":90.4,"accuracy_m":12.5,"sample_sequence":123,"sampled_at":"<UTC RFC 3339 device sample time>"}
```

Candidate response: `200` with an accepted flag and the server `received_at`; the server timestamp, not the device clock, is the stored operational timestamp. The server validates authenticated Driver/Pool ownership, active-ride status, coordinates, freshness, accuracy, and ordering. The numeric thresholds and whether `sample_sequence` is viable across devices/app restarts require P2-5 approval.

**Passenger tracking/ETA read:**

```http
GET /api/v1/rides/{ride_id}/tracking/
```

Candidate `200` representation contains only the caller's ride ID/status, the assigned Driver's current allowed location (or an explicit unavailable state), and status-appropriate individualized pickup/destination ETA values with freshness timestamps. It returns no co-passenger coordinates. Ownership-hidden `404` applies to another user's ride; terminal-state representation omits coordinates and ETAs. Exact JSON names, polling/refresh behavior, and whether unavailable data is `null` or a typed state require contract approval.

**Admin incident GPS read:**

Candidate `POST /api/v1/admin/sensitive-location-access/` request:

```json
{"ride_id":"<decimal-string>","target_user_id":"<decimal-string>","complaint_id":"<decimal-string or null>","emergency_report_id":"<decimal-string or null>","include_history":false,"reason":"<non-empty reason>"}
```

Exactly one incident reference is proposed, and the target must be directly involved in the referenced ride. Write the append-only audit record in the same transaction before returning any location; on audit failure return no data. Whether this is a separate endpoint or extends `ADMIN-SENS-01`, whether history can be requested, what incident states allow access, and the new audit action/target schema require P2-6 approval.

**Phase 1 wire additions:** `POST /rides/` candidate request field `pool_preference` accepts `ANY` or `FEMALE_ONLY`; only a Passenger whose stored gender is FEMALE may request FEMALE_ONLY. Passenger ride/pool response projections expose only the source-approved composition label to FEMALE Passengers and never gender counts or another Passenger's gender. Candidate Admin `GET /admin/deferred-purges/` is read-only and returns only account ID/role, unresolved hold type and ID, deletion/grace/restore timestamps; phone/gender and any purge mutation remain absent. These two response schemas are proposals, while the underlying behavior/privacy is source-locked.

### 19.4 Owner decisions required before Phase 2 coding

| ID | Decision for owner | Recommended review disposition (not selected) |
|---|---|---|
| P2-1 | Approve the Phase 2 API/schema addendum and explicitly grant implementation authorization for the revised contract. OD-1 through OD-10 remain selected as recorded and are not reopened. | Approve after reviewing §§19.2–19.5, or give corrections. |
| P2-2 | Supply or approve the exact current official DNCC+DSCC GeoJSON artifact, including boundary edition/effective date and confirmation that all intended extensions are covered. | Prefer one versioned official machine-readable source verified against both corporations; block deployment until its checksum and provenance are recorded. |
| P2-3 | Decide whether points exactly on the polygon boundary are accepted and whether a boundary activation affects existing queued REQUESTED rides. | Accept boundary points; apply a new version prospectively to new requests and future matching while preserving existing ride/fare snapshots. This recommendation is not selected. |
| P2-4 | Decide first-driver offer sequencing and timeout/retry semantics when up to three nearest Drivers are eligible. | Create short-lived offers for up to the three nearest eligible Drivers at once; the first valid acceptance transaction creates the single Pool and atomically closes the other offers. Use the existing five-minute deadline for the offer batch, then leave the ride REQUESTED and retry only on source-authorized triggers. This avoids holding a candidate list past the 2-minute location-snapshot lifetime. The source does not specify offer records, race behavior, or batch timeout. |
| P2-5 | Define the operational GPS validity thresholds needed to implement “stale” and accuracy checks, and how out-of-order device samples are identified while the stored time remains server-generated. | Proposed engineering defaults: reject samples more than 15 seconds old by client sample time, with accuracy worse than 100 m, and require a strictly increasing per-online-session sequence. Store server receipt time as the authoritative timestamp and reject device times more than 5 seconds in the future. These numeric defaults and client-sample fields are not source-locked and require approval. |
| P2-6 | Define the Admin incident-access projection for GPS: current location only or retained history, eligible incident/target relationships, access duration, and audit representation. | Allow current location plus only the affected ride's retained GPS history (at most 24 hours, unless that exact ride evidence is under the approved unresolved incident hold); require one directly related Driver/ride and one typed complaint/emergency reference; require a non-empty reason and append-only audit before disclosure. Default access remains none. Existing OD-9 phone/gender rules are not silently extended. |

The remaining wire names and ordinary engineering choices can be incorporated into the next reviewed contract without changing business rules. External SMS/routing/tile-provider procurement remains in the documented deployment stage; public community Nominatim/OSRM must not be used for unrestricted public-demo traffic.

### 19.5 Phase 1 contract/UI work to carry into the authorized implementation backlog

These are source-defined obligations, not new owner decisions. They are absent from the current endpoint/UI inventory and must be included when the owner authorizes the next implementation tranche:

- **Female-only pooling:** expose the source-defined Passenger preference `ANY` or `FEMALE_ONLY` for female Passengers only; male Passengers cannot select or join FEMALE_ONLY pools. Implement backend transactional revalidation, the approved privacy-safe composition labels for female Passengers, and no gender counts or other Passenger gender. If no eligible female-only match exists, show waiting without automatic fallback; the Passenger may cancel and re-request with ANY. Add matching API and frontend coverage without changing self-declared gender rules.
- **Admin deferred-purge list:** add an Admin-only read-only API and screen showing only the account, unresolved complaint/emergency hold item, and grace dates needed to administer the purge deferral. Keep phone/gender hidden. No purge override or automatic hold cap is authorized.
- **Driver online polling:** implement the selected OD-6 behavior to poll assigned Pools and the recipient notification list while the Driver is online, without extending the server-side five-minute acceptance deadline. Fifteen seconds is an implementation interval, not a business rule.

These Phase 1 items can be implemented from existing authority once the owner authorizes the API/implementation revision; no additional product decision is proposed for them.

**Approval boundary remains unchanged:** Rev2 is still **REVIEW DRAFT — AWAITING OWNER APPROVAL** and implementation authorization is still **NOT GRANTED**. This owner-review addendum does not change the approval state or authorize code, schema, migration, provider, or service-area changes. The companion register continues to record only the selected OD-1 through OD-10 decisions.
