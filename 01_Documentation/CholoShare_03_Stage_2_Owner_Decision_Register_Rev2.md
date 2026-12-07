# CholoShare Stage 2 — Owner Decision Register for API Contract Rev2

**Status: OD-1 through OD-10 SELECTED — API Contract Rev2 remains REVIEW DRAFT — AWAITING OWNER APPROVAL**
**No implementation is authorized by this register.**

This register records the owner selections for OD-1 through OD-10. They do not override the controlling Product Requirements Rev5 closure, Stage 1 closure/schema, UI/UX Section 22, Figma handoff, or earlier explicit owner decisions. No additional owner decisions are recorded. API Contract Rev2 Section 5.5 specifies the minimal ADMIN-SENS-01 request/response serialization under OD-9, using existing schema fields; Section 5.6 records its source/schema basis. Rev1 remains unchanged.

## Owner selections recorded

| Decision | Selected direction |
|---|---|
| OD-1 | A: `{data, meta}` success and sanitized `{error:{code,message,fields,request_id}}` error envelope; GET 200, create 201, action 200, logout 204; validation 400, rate limit 429, provider unavailable 503, safe unexpected/audit failure 500; preserve 401/403/404/409. |
| OD-2 | IDs A: decimal strings; pagination A: cursor ordered by `(created_at DESC, id DESC)` where available; UTC RFC 3339 `Z` timestamps. No numeric page-size maximum is proposed. |
| OD-3 | B: keep Rev1 refresh/logout paths; refresh cookie Path `/api/v1/auth/`. Cookie name remains an implementation setting. |
| OD-4 | Handle A and mutation split 2: same opaque operation-handle response shape for eligible/ineligible requests; ineligible handles are non-disclosing no-ops; `AUTH-03` verifies only and the authenticated domain command applies the purpose-bound mutation using the consumed owner-bound challenge ID. |
| OD-5 | Authenticated Passenger/Driver; route preview returns distance plus GeoJSON geometry; temporary provider outage 503; invalid/upstream response 502; valid reverse-geocode response without an address preserves coordinates and returns blank address. |
| OD-6 | B: poll assigned pools and notification list while Driver is online; 15 seconds is a proposed implementation interval, not a source-defined business rule. It does not extend the server deadline. |
| OD-7 | A: separate create-only `POST /admin/complaints/{id}/notes/`, allowed only before `RESOLVED`; no API edit/delete and no post-resolution note creation. Existing post-resolution evidence policy remains unchanged. |
| OD-8 | B: list and mark one recipient-owned notification read; no read-all or unread-count endpoint. |
| OD-9 | A for each subdecision: description in Admin emergency detail but not queue; sensitive target sets follow direct complaint/emergency participation; ordinary response projection is the source-compatible operational set in Rev2, excluding phone, gender and exact locations. |
| OD-10 | A: same actor repeating an already-applied action gets 200 and the current result; side effects are not repeated. Competing state transitions retain source-defined 409 behavior. |

These are the ten selected owner decisions recorded in this register. They do not approve API Contract Rev2 or authorize implementation. ADMIN-SENS-01 serialization is specified in Rev2 Sections 5.5-5.6 under OD-9; this contract detail does not add an owner decision. The registration command is owner-approved as AUTH-09 POST /auth/registration/complete/ and its authentication/session behavior is recorded in Rev2 Sections 3.2, 5.2, 5.3, and 18; this resolves the earlier route dependency without changing Rev1.

## OD-1 — Common response and HTTP status conventions

**Source says:** sanitized responses; preserve the required 401 authentication, 403 authorization, 404 ownership-hiding, and 409 state-conflict semantics. Never reveal internal errors or protected object existence.

**Source does not say:** success envelope, exact validation/rate-limit/provider/audit-error codes, or all success status codes.

| Option | Contract direction | Consequence |
|---|---|---|
| A | Common `{data, meta}` success and `{error:{code,message,fields,request_id}}` failure envelope. GET=200, create=201, successful action=200, logout=204; validation=400, rate limit=429, provider unavailable=503, safe unexpected/audit failure=500, plus locked 401/403/404/409. | Consistent client handling; commits to a larger set of statuses not fixed by source. |
| B | Direct resource JSON on success and a common sanitized `error` object on failures; same source-locked 401/403/404/409, with remaining status mappings selected per endpoint. | Less success wrapping; endpoint-by-endpoint status documentation is larger. |

**Owner decision recorded:** Option A selected. The 204 logout response has no body. OD-5 additionally selects 502 for invalid/upstream location responses.

## OD-2 — JSON identifier and collection conventions

**Source/schema says:** resource primary keys are bigint; URL IDs can be decimal path segments. Collections need ownership filters and stable ordering. No page-size number is approved.

**Source does not say:** JSON ID encoding, pagination protocol, ordering, cursor format, page-size limits, or timestamp fractional precision.

| Option | Contract direction | Consequence |
|---|---|---|
| A | Encode IDs as decimal strings; use cursor pagination ordered by `(created_at DESC, id DESC)` where available; serialize timestamps as UTC RFC 3339 with `Z`. | Avoids JavaScript integer precision loss and offset drift; requires cursor support and suitable sort fields. |
| B | Encode IDs as JSON numbers; use limit/offset pagination with explicit stable ordering; serialize UTC timestamps as RFC 3339 with `Z`. | Simpler clients and database paging; large IDs may exceed JavaScript’s exact integer range and offset pages can shift during writes. |

Neither option supplies a numeric page-size maximum; if one is wanted, specify it separately. Filters must remain allow-listed and cannot override ownership.

**Owner decision recorded:** IDs option A and pagination option A selected. No page-size maximum was selected; do not invent one.

## OD-3 — Refresh-cookie scope

**Source says:** refresh token is Secure, HttpOnly, same-site (`SameSite=Lax`) and CSRF-protected; it is not in JSON or local storage. Rev1 routes refresh and logout separately.

**Source does not say:** cookie name/path. One cookie path cannot equal two disjoint routes.

| Option | Contract direction | Consequence |
|---|---|---|
| A | Move refresh/logout beneath a shared `/auth/session/` path and scope the cookie to that path. | Narrower cookie scope; changes Rev1 route paths and frontend integration. |
| B | Keep Rev1 route paths and set cookie path to `/api/v1/auth/`. | No route change; browser also sends the HttpOnly cookie to other auth paths, so server handling must ignore it outside refresh/logout. |

Cookie name is an implementation identifier; owner may accept a descriptive name such as `cholo_refresh` or specify another.

**Owner decision recorded:** Option B selected. Keep the existing Rev1 refresh/logout paths and set cookie Path `/api/v1/auth/`. The cookie name remains an implementation setting; retain Secure, HttpOnly, SameSite=Lax, CSRF and Origin protections.

## OD-4 — OTP registration/resend and mutation sequencing

**Source/schema says:** use one canonical challenge request and one canonical challenge verifier; purpose values are `PHONE_VERIFICATION`, `PHONE_CHANGE`, `GENDER_CHANGE`, `ACCOUNT_RESTORE`; challenges expire in 5 minutes, have 5 wrong attempts, and obey the fixed phone/IP/cooldown limits. A resend invalidates the prior challenge. Existing partial uniqueness is by `(user,purpose)` while the row is unconsumed and uninvalidated. The public API must not disclose account/phone existence.

**Source does not say:** how the API gives a verification handle for both an eligible challenge and a request for which no matching unverified account exists, while preserving exact challenge identification and creating no orphan challenge. It also does not settle whether domain mutation occurs in the verifier or a follow-up endpoint.

| Option | Contract direction | Consequence |
|---|---|---|
| A | Return an opaque operation handle with the same response shape for eligible and ineligible requests; eligible handles bind one exact challenge/purpose/owner, while ineligible handles are non-disclosing no-ops. | Preserves public response shape and exact challenge identification. Handle encoding/storage is an implementation detail and must respect expiry, no-enumeration, and the existing schema; no new registration proof-use field is approved. |
| B | Return the actual `challenge_id` only when a challenge is created; keep all other response fields generic. | Uses existing schema directly; the presence/absence of a valid challenge identifier can reveal account eligibility and conflicts with the no-enumeration requirement. |
| C | Return no handle and verify using phone/purpose/code, selecting the deterministic current challenge on the server. | Avoids returning an existence-bearing handle; conflicts with the earlier exact-challenge identification decision unless the owner explicitly changes that requirement. |

For mutation completion, choose one:

1. `AUTH-03` verifies the OTP and performs the purpose-bound action in the same transaction; purpose-specific verification payloads carry the required new gender/password/confirmation where needed. This centralizes verification but varies the endpoint body by purpose.
2. `AUTH-03` verifies only; an authenticated domain command then applies the mutation using the consumed, owner-bound challenge ID. This keeps commands separate but requires single-use proof checks and clear routing for registration/restore.

**Owner decision:** approve the handle/enumeration approach and the verification/mutation split. `PROF-03` must not become a second endpoint that verifies an OTP.

**Owner decision recorded:** Handle option A and mutation split 2 selected. Preserve the five-minute challenge lifetime and partial-unique state-marker behavior. No placeholder challenge may be created for an ineligible account. For `PHONE_VERIFICATION`, `AUTH-03` consumes the challenge and issues a five-minute registration-scoped token; owner-approved `AUTH-09 POST /auth/registration/complete/` alone accepts it via `Authorization: Bearer <registration_token>`, validates token subject, challenge ID, owner, purpose, consumed state, and expiry, then atomically applies verification, and issues the normal session only in the first successful response. Replays do not repeat state changes or issue another session. The token is rejected by normal JWT authentication and every other endpoint. Existing `OtpChallenge` and `UserAccount.phone_verified_at` fields support the application-level conditional NULL-to-timestamp replay guard; no unused-proof or new schema field is introduced. For other purposes, `AUTH-03` verifies only and the authenticated domain command applies the consumed owner-bound challenge; `PROF-03` is not a second verifier.

## OD-5 — Phase 1 location endpoint wire behavior

**Source says:** Nominatim is called through the backend on explicit submit, with normalized-query cache for 24 hours, provider-policy compliance, rate limiting and attribution. Reverse-geocode failure preserves coordinates and leaves the address blank. Phase 1 route preview is informational and never controls fare/matching. Zone snap over 750m is rejected.

**Source does not say:** whether search/preview is anonymous or authenticated, exact JSON names/geometry format, whether route duration is returned, or exact Phase 1 provider-failure envelope/status.

| Choice | Alternatives | Consequence |
|---|---|---|
| Access | Allow anonymous search/preview; or require authenticated Passenger/Driver. | Anonymous supports pre-registration location selection; auth reduces public provider use but restricts the UX. |
| Route output | Return distance only; or distance plus GeoJSON geometry; or distance plus encoded polyline. | More geometry improves map rendering but increases payload/client complexity. All remain informational. |
| Failure | Safe 502 upstream error; safe 503 temporary-unavailable error; or a successful response with blank address only for reverse-geocode failure. | Must not fabricate results or block ride creation merely because informational preview failed. Exact behavior remains a client contract choice. |

Numeric provider limits remain configuration/vendor work constrained by provider terms; this register does not invent numbers.

**Owner decision recorded:** authenticated Passenger/Driver access selected; distance plus GeoJSON geometry for route preview; temporary provider outage 503; invalid/upstream response 502; a valid reverse-geocode response without an address returns the original coordinates and blank address. Existing provider policy, caching, attribution and rate limits remain unchanged.

## OD-6 — Driver assignment and five-minute deadline presentation

**Source says:** acceptance deadline is five minutes; timeout is server-side; `DRIVER_POOL_ASSIGNED` notification is approved and created in the assignment transaction, visible after commit. No new proposal notification is allowed.

**Source does not say:** whether the foreground app polls, refreshes on focus, uses manual refresh, or combines these; no polling interval is set.

| Option | Consequence |
|---|---|
| A: foreground refresh on app focus plus notification inbox refresh | Lower request volume; assignment may not appear immediately while screen remains open. |
| B: periodic polling of `/pools/assigned/` and notification list while online | Faster visible updates; adds request load. Select an implementation interval without changing source business timing. |
| C: manual refresh only | Lowest request volume; Driver may miss the five-minute action window unless the UI clearly presents stale state. |

**Owner decision recorded:** Option B selected. Fifteen seconds is a proposed implementation interval while the Driver is online, not a source-defined business rule; it does not alter or extend the server-side five-minute deadline.

## OD-7 — ComplaintNote API placement and post-resolution additions

**Source/owner decisions say:** Admin-only ComplaintNote; `internal_notes` remains unused; `decision_note` and audit `reason` are separate; evidence is retained while unresolved, then follows the approved post-resolution retention/deletion policy with no invented duration. No database append-only protection is approved for ComplaintNote.

**Source does not say:** separate notes route versus note field on review/decision actions, or whether new notes may be added after resolution.

| Option | Contract direction | Consequence |
|---|---|---|
| A | Separate `POST /admin/complaints/{id}/notes/`, `{ "note": "..." }`; create-only through API; allow notes only before RESOLVED. | Clear note resource and audit boundary; blocks adding context after resolution. |
| B | Optional `note` on COMP-04/COMP-05; create a ComplaintNote in the same transaction as the review/decision. | Fewer routes and atomic association; couples note creation to status actions. |
| C | Same as A or B, but allow new notes after RESOLVED until evidence cleanup. | Allows post-resolution context; adds evidence after the source-defined resolution point. |

No option authorizes editing/deleting unresolved evidence or an invented retention duration. The approved post-resolution handling still governs cleanup/redaction.

**Owner decision recorded:** Option A selected. Create notes only through the separate Admin route and only while the complaint is unresolved; do not add post-resolution notes. Existing post-resolution evidence-retention/deletion policy continues to govern stored notes without an invented duration.

## OD-8 — Notification read behavior

**Source/schema says:** recipient-only in-app notifications; five approved types; 30-day retention; `read_at` exists. Restricted sessions have no notification access.

**Source does not say:** whether read state is user-mutable or which read/unread operations are required.

| Option | Contract direction | Consequence |
|---|---|---|
| A | Read-only inbox; no mark-read or unread-count operation. | Minimal API; no persistent user read state despite the existing column. |
| B | List plus mark-one-read for recipient-owned notification; no read-all/count endpoint. | Supports basic inbox behavior with limited operations. |
| C | List, mark-one/read-all, and unread count. | Richer inbox UX; more routes, state semantics and concurrency tests. |

**Owner decision recorded:** Option B selected. Users may list their own notifications and mark one recipient-owned notification read through `read_at`. No read-all or unread-count API is included; restricted sessions receive no notification access.

## OD-9 — Admin projections, emergency description and sensitive-access target

**Source says:** ordinary Admin view is operational/read-only, hiding phone, gender and exact GPS by default. Sensitive access needs exactly one typed incident reference, non-empty reason, same-transaction audit before disclosure; existing owner decision allows phone or gender individually, never GPS/password/OTP/token/unrelated data. Admin may view emergency reports; Passenger never sees report description.

**Still unclear:** normal Admin visibility of `EmergencyReport.description`, exact JSON projection, and the full “directly involved target” set for sensitive access.

| Decision | Alternatives and consequence |
|---|---|
| Emergency description | A. Include description in Admin emergency detail under ordinary Admin report access; no description in queue. B. Treat it as sensitive and require audited access; this requires explicit approval to extend the sensitive-field allowlist beyond phone/gender, or else the description remains unavailable. |
| Sensitive target | A. Complaint participants = complainant or complaint Driver; emergency participants = reporter, pool Driver, and Passengers whose rides are linked by `EmergencyReportRide`. B. Narrow further to incident reporter/subject only. A follows direct schema relationships and enables more investigations; B is stricter but may exclude an involved ride Passenger. |
| Ordinary response | A. Use only source-listed operational fields: names, vehicle, status, seats, zone, fare/payment, and history; phone/gender/exact location excluded. B. Owner supplies a narrower field-by-field allowlist. |

**Owner decision recorded:** Option A selected for all three subdecisions. Emergency descriptions appear only in Admin emergency detail, not the queue; target sets are complainant or complaint Driver, and emergency reporter, pool Driver, or linked ride Passenger; ordinary projections include only the operational fields described above. Phone/gender remain in the separately audited endpoint, with the existing one-field-per-request allowlist.

## OD-10 — Repeated state-changing request response

**Source says:** matching attempts are idempotent; cancellation cannot release seats twice; state changes are serialized and revalidated. A generic `Idempotency-Key` is not required.

**Source does not say:** whether repeating an already-applied action returns the current state or a conflict.

| Option | Consequence |
|---|---|
| A: return current resulting representation (200) when the same actor repeats an already-applied action | Friendly to network retries; requires operation-specific duplicate detection and must not repeat side effects. |
| B: return 409 with current safe state | Explicit conflict semantics; clients must distinguish harmless replay from a competing state change. |

**Owner decision recorded:** Option A selected. Replays return 200/current result without repeating side effects; distinct competing state changes retain source-defined conflict handling.

## Decision register status

OD-1 through OD-10 are selected and transcribed into API Contract Rev2. The contract remains REVIEW DRAFT - AWAITING OWNER APPROVAL; this register does not approve it or authorize implementation. No additional owner decisions are recorded. Rev2 Section 5.6 resolves the previously listed issues from authority, prior owner decisions, inherited Rev1 fields, and verified schema wherever possible; ADMIN-SENS-01 now has explicit minimal serialization consistent with OD-9 and existing schema, without an additional owner decision. The backend suite is reported 105/105 PASS; requirement-level B7, API/privacy tests, and full ERD reconciliation remain separate technical verification tasks; the registration-command route dependency is resolved by AUTH-09.
