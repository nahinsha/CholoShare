import { createContext, useCallback, useContext, useEffect, useId, useRef, useState } from 'react'
import logoUrl from '../../03_Brand_Assets/CholoShare_Logo_FINAL.png'
import { api, apiAll, restoreSession, setAccessToken } from './api'
import MapPicker from './MapPicker'
import './App.css'
import './Auth.css'
import './RideRequest.css'

const money = (poisha) => (poisha == null ? '—' : `৳${(Number(poisha) / 100).toFixed(2)}`)
const fareAmount = (fare) => fare?.amount_due_poisha ?? fare?.final_poisha ?? null
const date = (value) => value ? new Date(value).toLocaleString() : '—'
const label = (value) => String(value ?? '').replaceAll('_', ' ').toLowerCase().replace(/\b\w/g, (c) => c.toUpperCase())
const unwrapList = (value) => Array.isArray(value) ? value : value?.results || []
const normalizeBangladeshPhone = (value) => {
  const phone = String(value || '').trim().replace(/[\s()-]/g, '')
  return /^01\d{9}$/.test(phone) ? `+880${phone.slice(1)}` : phone
}

const VEHICLE_CAPACITY = { PRIVATE_CAR: [1, 7], CNG: [1, 3], LEGUNA: [8, 14], BIKE: [1, 1], RICKSHAW: [1, 2] }
const RIDE_VEHICLES = [
  { value: 'ANY', label: 'Any ride', icon: '✦', detail: 'Best available' },
  { value: 'PRIVATE_CAR', label: 'Private Car', icon: '🚙', detail: '1–7 seats' },
  { value: 'CNG', label: 'CNG', icon: '🛺', detail: '1–3 seats' },
  { value: 'LEGUNA', label: 'Leguna', icon: '🚐', detail: '8–14 seats' },
  { value: 'BIKE', label: 'Bike', icon: '🏍️', detail: '1 seat' },
  { value: 'RICKSHAW', label: 'Rickshaw', icon: '🚲', detail: '1–2 seats' },
]
const ApiFormContext = createContext({})

const NAV = {
  PASSENGER: [
    ['home', 'Overview'], ['request', 'Request a ride'], ['rides', 'Trips & history'],
    ['safety', 'Safety & complaints'], ['notifications', 'Notifications'], ['settings', 'Settings'],
  ],
  DRIVER: [
    ['home', 'Overview'], ['vehicle', 'Vehicle'], ['availability', 'Availability'],
    ['pools', 'Assigned trips'], ['earnings', 'Earnings & history'], ['safety', 'Safety & notices'],
    ['notifications', 'Notifications'], ['settings', 'Settings'],
  ],
  ADMIN: [
    ['home', 'Overview'], ['people', 'People & vehicles'], ['operations', 'Rides & pools'],
    ['emergencies', 'Emergency queue'], ['complaints', 'Complaints'], ['service-area', 'Service area'], ['audit', 'Audit log'], ['security-events', 'Security events'],
    ['sensitive', 'Restricted access'],
  ],
}

function App() {
  const [user, setUser] = useState(null)
  const [screen, setScreen] = useState('home')
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState(null)
  const [refreshKey, setRefreshKey] = useState(0)
  const [emergencyContext, setEmergencyContext] = useState(null)
  const [rideTarget, setRideTarget] = useState(null)

  useEffect(() => {
    let active = true
    restoreSession().then((session) => { if (active && session) setUser(session) })
    return () => { active = false }
  }, [])

  useEffect(() => {
    const navigate = (event) => setScreen(event.detail)
    const setEmergency = (event) => setEmergencyContext(event.detail)
    const openRide = (event) => { setRideTarget({ id: String(event.detail), nonce: Date.now() }); setScreen('rides') }
    const expire = () => { setUser(null); setNotice({ kind: 'error', text: 'Your session expired. Sign in again to continue.' }) }
    const refresh = () => setRefreshKey((n) => n + 1)
    window.addEventListener('navigate', navigate)
    window.addEventListener('driver-emergency-context', setEmergency)
    window.addEventListener('open-passenger-ride', openRide)
    window.addEventListener('auth-expired', expire)
    window.addEventListener('refresh-data', refresh)
    return () => { window.removeEventListener('navigate', navigate); window.removeEventListener('driver-emergency-context', setEmergency); window.removeEventListener('open-passenger-ride', openRide); window.removeEventListener('auth-expired', expire); window.removeEventListener('refresh-data', refresh) }
  }, [])

  useEffect(() => {
    if (user?.role !== 'PASSENGER' || screen !== 'rides') return undefined
    const timer = window.setInterval(() => window.dispatchEvent(new Event('refresh-data')), 5000)
    return () => window.clearInterval(timer)
  }, [user?.role, screen])

  useEffect(() => {
    if (!user) return
    let active = true
    api('/auth/me/').then((fresh) => { if (active && JSON.stringify(fresh) !== JSON.stringify(user)) setUser(fresh) }).catch(() => {})
    return () => { active = false }
  }, [refreshKey, user])

  const run = useCallback(async (task, successMessage) => {
    setBusy(true)
    setNotice(null)
    try {
      const result = await task()
      if (successMessage) setNotice({ kind: 'success', text: successMessage })
      setRefreshKey((n) => n + 1)
      return result
    } catch (error) {
      setNotice({ kind: 'error', text: error.message, details: error.fields })
      return null
    } finally {
      setBusy(false)
    }
  }, [])

  const clearFieldErrors = useCallback((fieldNames) => {
    setNotice((current) => {
      if (!current?.details) return current
      const details = { ...current.details }
      fieldNames.forEach((field) => { delete details[field] })
      if (Object.keys(details).length === Object.keys(current.details).length) return current
      return { ...current, details }
    })
  }, [])

  const logout = async () => {
    setBusy(true)
    setNotice(null)
    try {
      // The API's safe GET path bootstraps the CSRF cookie consumed by API
      // requests. Keep the CSRF cookie on the same proxied origin as logout.
      const csrfResponse = await fetch('/api/v1/auth/login/', { credentials: 'include' })
      // This existing API path is POST-only; its 405 GET response still sets
      // the CSRF cookie in middleware before the logout POST.
      if (csrfResponse.status !== 405) throw new Error('Could not refresh secure sign-out. Confirm that the backend is running and try again.')
      await api('/auth/logout/', { method: 'POST', auth: false })
      setAccessToken(null)
      setUser(null)
      setScreen('home')
    } catch (error) {
      setNotice({ kind: 'error', text: error.message, details: error.fields })
    } finally {
      setBusy(false)
    }
  }

  if (!user) return <ApiFormContext.Provider value={notice?.details || {}}><AuthScreen onAuthenticated={setUser} run={run} busy={busy} notice={notice} onDismissNotice={() => setNotice(null)} /></ApiFormContext.Provider>

  const role = user.role
  const restricted = user.account_status === 'DELETION_PENDING' || user.is_suspended
  const nav = restricted
    ? role === 'PASSENGER'
      ? [['rides', 'Trips & history'], ['settings', 'Settings']]
      : role === 'DRIVER'
        ? [['pools', 'Assigned trips'], ['safety', 'Safety & notices'], ['settings', 'Settings']]
        : NAV.ADMIN
    : NAV[role] || NAV.PASSENGER
  const currentScreen = nav.some(([id]) => id === screen) ? screen : nav[0][0]
  return (
    <ApiFormContext.Provider value={notice?.details || {}}><div className="app-frame">
      {role === 'DRIVER' && <DriverTracking user={user} refreshKey={refreshKey} />}
      <aside className="sidebar">
        <Brand />
        <div className="signed-in"><span className="avatar">{user.full_name?.slice(0, 1) || 'C'}</span><div><strong>{user.full_name}</strong><small>{label(role)} account</small></div></div>
        <nav aria-label="Main navigation">{nav.map(([id, text]) => <button key={id} className={currentScreen === id ? 'nav-item selected' : 'nav-item'} onClick={() => setScreen(id)}>{text}</button>)}</nav>
        <button className="nav-item logout" onClick={logout} disabled={busy}>Sign out</button>
      </aside>
      <main className="main-area">
        <header className="topbar"><div className="topbar-heading"><Brand className="brand mobile-brand" /><div><span className="eyebrow">CholoShare · Ride service</span><h1>{nav.find(([id]) => id === currentScreen)?.[1] || 'Overview'}</h1></div></div><button className="icon-button" title="Refresh current screen" onClick={() => setRefreshKey((n) => n + 1)}>↻ <span>Refresh</span></button></header>
        {notice && <Notice notice={notice} onDismiss={() => setNotice(null)} />}
        {user.account_status === 'DELETION_PENDING' && <p className="inline-note" role="status">Account deletion is pending. New account and business actions are restricted. Resolve any active trip if required, or open Settings to request restoration.</p>}
        {user.is_suspended && <p className="inline-note" role="status">This account is suspended. Only server-authorized actions needed to resolve an existing trip remain available.</p>}
        <Workspace role={role} screen={currentScreen} user={user} run={run} busy={busy} refreshKey={refreshKey} emergencyContext={emergencyContext} rideTarget={role === 'PASSENGER' ? rideTarget : null} clearFieldErrors={clearFieldErrors} />
        <footer className="footer-note">Trip availability, status, fare and payment are confirmed by CholoShare. Payment is handled directly between the Passenger and Driver.</footer>
      </main>
    </div></ApiFormContext.Provider>
  )
}

function Brand({ className = 'brand' }) {
  return <a href="#home" className={className} aria-label="CholoShare home"><img src={logoUrl} alt="CholoShare official logo" /><span>Travel together</span></a>
}

function Notice({ notice, onDismiss }) {
  const errors = Object.entries(notice.details || {})
  return <div className={`notice ${notice.kind}`} role={notice.kind === 'error' ? 'alert' : 'status'}><div><strong>{notice.text}</strong>{errors.length > 0 && <ul>{errors.map(([key, values]) => <li key={key}>{label(key)}: {Array.isArray(values) ? values.join(' ') : values}</li>)}</ul>}</div><button onClick={onDismiss} aria-label="Dismiss message">×</button></div>
}

function AuthScreen({ onAuthenticated, run, busy, notice, onDismissNotice }) {
  const [mode, setMode] = useState('login')
  const [stage, setStage] = useState('details')
  const [registration, setRegistration] = useState({ full_name: '', phone_number: '', password: '', gender: 'FEMALE', role: 'PASSENGER' })
  const [phone, setPhone] = useState('')
  const [password, setPassword] = useState('')
  const [operation, setOperation] = useState('')
  const [challenge, setChallenge] = useState(null)
  const [code, setCode] = useState('')
  const [resendAt, setResendAt] = useState(0)
  const [clock, setClock] = useState(0)
  const [otpDeliveryMode, setOtpDeliveryMode] = useState(null)
  const resendSeconds = resendAt ? Math.max(0, Math.ceil((resendAt + 60_000 - clock) / 1000)) : 0

  useEffect(() => {
    if (!resendAt) return undefined
    const timer = window.setInterval(() => setClock(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [resendAt])

  const startRegistration = async (event) => {
    event.preventDefault()
    const phoneNumber = normalizeBangladeshPhone(registration.phone_number)
    const ok = await run(() => api('/auth/register/', { method: 'POST', body: { ...registration, phone_number: phoneNumber }, auth: false }), 'Registration received. Verify your phone to activate your account.')
    if (!ok) return
    setPhone(phoneNumber)
    setStage('otp')
    const request = await run(() => api('/auth/otp/request/', { method: 'POST', body: { phone_number: phoneNumber, purpose: 'PHONE_VERIFICATION' }, auth: false }), 'A verification request was created.')
    if (request) { setOperation(request.operation_handle); setOtpDeliveryMode(request.delivery_mode); setClock(Date.now()); setResendAt(Date.now()) }
  }

  const resendRegistrationCode = async () => {
    const request = await run(() => api('/auth/otp/request/', { method: 'POST', body: { phone_number: phone, purpose: 'PHONE_VERIFICATION' }, auth: false }), 'A new verification request was created.')
    if (request) { setOperation(request.operation_handle); setOtpDeliveryMode(request.delivery_mode); setClock(Date.now()); setResendAt(Date.now()); setCode('') }
  }

  const verifyRegistration = async (event) => {
    event.preventDefault()
    const result = await run(() => api('/auth/otp/verify/', { method: 'POST', body: { operation_handle: operation, code }, auth: false }), 'Phone verified. Completing registration…')
    if (!result) return
    if (result.registration_token && result.challenge_id) {
      const complete = await run(() => api('/auth/registration/complete/', { method: 'POST', body: { challenge_id: result.challenge_id }, auth: false, headers: { Authorization: `Bearer ${result.registration_token}` } }), 'Your account is ready.')
      if (complete?.access_token) {
        setAccessToken(complete.access_token)
        const me = await api('/auth/me/')
        onAuthenticated(me)
      } else setChallenge(result)
    } else setChallenge(result)
  }

  const completePending = async (event) => {
    event.preventDefault()
    const data = await run(() => api('/auth/registration/complete/', { method: 'POST', body: { challenge_id: challenge.challenge_id }, auth: false, headers: { Authorization: `Bearer ${challenge.registration_token}` } }), 'Your account is ready.')
    if (data?.access_token) { setAccessToken(data.access_token); onAuthenticated(await api('/auth/me/')) }
  }

  const signIn = async (event) => {
    event.preventDefault()
    await run(async () => {
      // A safe API GET initializes the CSRF cookie required by API login.
      let csrfResponse
      try {
        csrfResponse = await fetch('/api/v1/auth/login/', { credentials: 'include' })
      } catch {
        throw new Error('Could not reach secure sign-in. Confirm that the backend is running and try again.')
      }
      if (csrfResponse.status !== 405) throw new Error('Could not initialize secure sign-in. Confirm that the Django backend is available.')
      const data = await api('/auth/login/', { method: 'POST', body: { phone_number: normalizeBangladeshPhone(phone), password }, auth: false })
      setAccessToken(data.access_token)
      const me = await api('/auth/me/')
      onAuthenticated(me)
      return data
    })
  }


  const isOtpStage = mode === 'register' && stage === 'otp'
  const title = mode === 'login' ? 'Welcome Back!' : isOtpStage ? 'Verify your phone' : 'Create your account'
  const subtitle = mode === 'login'
    ? 'Sign in to continue your journey with CholoShare.'
    : isOtpStage
      ? 'Enter the verification code sent to your phone to activate your account.'
      : 'Create an account to start sharing rides with CholoShare.'

  return <div className="auth-page">
    <header className="auth-header">
      <a href="#home" className="auth-brand" aria-label="CholoShare home">
        <img src={logoUrl} alt="CholoShare official logo" />
      </a>
      <p>Travel together. Go further.</p>
    </header>
    <main className="auth-main">
      <img className="auth-road-art" src="/auth-road.svg" alt="" aria-hidden="true" />
      <section className={`auth-card ${isOtpStage ? 'auth-card-otp' : ''}`} aria-labelledby="auth-title">
        <div className="auth-tabs" role="tablist" aria-label="Account access">
          <button type="button" role="tab" aria-selected={mode === 'login'} className={mode === 'login' ? 'active' : ''} onClick={() => { setMode('login'); setStage('details') }}>
            <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="7" r="3.5" /><path d="M5 20v-1.5a7 7 0 0 1 14 0V20z" /></svg>
            Sign in
          </button>
          <button type="button" role="tab" aria-selected={mode === 'register'} className={mode === 'register' ? 'active' : ''} onClick={() => { setMode('register'); setStage('details') }}>
            <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="9" cy="7" r="3.5" /><path d="M2 20v-1.5a7 7 0 0 1 14 0V20M19 8v8m-4-4h8" /></svg>
            Create account
          </button>
        </div>
        {notice && <Notice notice={notice} onDismiss={onDismissNotice} />}
        <div className="auth-intro">
          <h1 id="auth-title">{title}</h1>
          <p>{subtitle}</p>
        </div>
        {mode === 'login' && <>
          <form className="auth-form" onSubmit={signIn}>
            <Field label="Phone number" type="tel" inputMode="tel" value={phone} onChange={setPhone} placeholder="01XXXXXXXXX" autoComplete="tel" required />
            <Field label="Password" type="password" value={password} onChange={setPassword} autoComplete="current-password" required />
            <button className="primary wide auth-submit" disabled={busy}>Sign in <span aria-hidden="true">→</span></button>
          </form>
          <p className="fine-print auth-fine-print">Password reset is not available. Account restoration can be requested from account settings while signed in.</p>
        </>}
        {mode === 'register' && stage === 'details' && <>
          <form className="auth-form" onSubmit={startRegistration}>
            <Field label="Full name" value={registration.full_name} onChange={(v) => setRegistration({ ...registration, full_name: v })} autoComplete="name" required />
            <Field label="Phone number" type="tel" inputMode="tel" value={registration.phone_number} onChange={(v) => setRegistration({ ...registration, phone_number: v })} placeholder="+8801XXXXXXXXX or 01XXXXXXXXX" autoComplete="tel" required />
            <Field label="Password" type="password" value={registration.password} onChange={(v) => setRegistration({ ...registration, password: v })} autoComplete="new-password" required />
            <Select label="I want to" value={registration.role} onChange={(v) => setRegistration({ ...registration, role: v })} options={['PASSENGER', 'DRIVER']} />
            <Select label="Gender" value={registration.gender} onChange={(v) => setRegistration({ ...registration, gender: v })} options={['FEMALE', 'MALE']} />
            <button className="primary wide auth-submit" disabled={busy}>Continue to verification <span aria-hidden="true">→</span></button>
          </form>
          <p className="fine-print auth-fine-print">Admin accounts cannot be created through public registration.</p>
        </>}
        {isOtpStage && <>
          <p className="auth-otp-guidance">Codes expire after five minutes. Up to five incorrect attempts are allowed.</p>
          {otpDeliveryMode === 'SIMULATED' && <p className="inline-note auth-dev-note" role="status">Development code: check the backend terminal. No SMS is sent.</p>}
          <form className="auth-form" onSubmit={verifyRegistration}>
            <Field label="Verification code" value={code} onChange={setCode} autoComplete="one-time-code" required />
            <button className="primary wide auth-submit" disabled={busy}>Verify phone <span aria-hidden="true">→</span></button>
          </form>
          <button type="button" className="text-button auth-resend" onClick={resendRegistrationCode} disabled={busy || resendSeconds > 0}>{resendSeconds > 0 ? `Resend code in ${resendSeconds}s` : 'Resend code'}</button>
          {challenge && <form className="auth-form auth-pending" onSubmit={completePending}><p className="fine-print">Verification succeeded; finish creating the session.</p><button className="primary wide auth-submit">Complete registration</button></form>}
        </>}
        <div className="auth-switch">
          <span>{mode === 'login' ? "Don't have an account?" : 'Already have an account?'}</span>
          <button type="button" onClick={() => { setMode(mode === 'login' ? 'register' : 'login'); setStage('details') }}>{mode === 'login' ? 'Create account' : 'Sign in'}</button>
        </div>
      </section>
    </main>
  </div>
}

function useFieldError(title) {
  const errors = useContext(ApiFormContext)
  const aliases = {
    'Full name': 'full_name', 'Phone number': 'phone_number', 'New phone number': 'new_phone_number',
    'Current password': 'current_password', 'Verification code': 'code', 'OTP verification code': 'code',
    'Vehicle type': 'vehicle_type', 'AC type': 'ac_type', 'Model name': 'model_name',
    'Ride ID': 'ride_id', 'Pool ID': 'pool_id', 'Report ID': 'report_id', 'Complaint ID': 'complaint_id',
  }
  const key = Object.keys(errors).find((candidate) => candidate === aliases[title] || label(candidate).toLowerCase() === title.toLowerCase())
  const value = key ? errors[key] : null
  return value == null ? '' : Array.isArray(value) ? value.join(' ') : String(value)
}

function Field({ label: title, value, onChange, type = 'text', ...props }) {
  const error = useFieldError(title)
  const errorId = `field-error-${useId()}`
  return <label className="field"><span>{title}</span><input type={type} value={value} onChange={(event) => onChange(event.target.value)} aria-invalid={Boolean(error)} aria-describedby={error ? errorId : undefined} {...props} />{error && <small className="inline-error" id={errorId} role="alert">{error}</small>}</label>
}
function submittedModelName(formElement) {
  const value = new FormData(formElement).get('model_name')
  return typeof value === 'string' ? value.trim() : ''
}
function Select({ label: title, value, onChange, options }) { const error = useFieldError(title); const errorId = `field-error-${useId()}`; return <label className="field"><span>{title}</span><select value={value} onChange={(event) => onChange(event.target.value)} aria-invalid={Boolean(error)} aria-describedby={error ? errorId : undefined}>{options.map((option) => <option key={option} value={option}>{option ? label(option) : 'Choose an option'}</option>)}</select>{error && <small className="inline-error" id={errorId} role="alert">{error}</small>}</label> }
function TextArea({ label: title, value, onChange, ...props }) { const error = useFieldError(title); const errorId = `field-error-${useId()}`; return <label className="field"><span>{title}</span><textarea value={value} onChange={(event) => onChange(event.target.value)} aria-invalid={Boolean(error)} aria-describedby={error ? errorId : undefined} {...props} />{error && <small className="inline-error" id={errorId} role="alert">{error}</small>}</label> }
function Submit({ children, busy, secondary = false }) { return <button className={secondary ? 'secondary' : 'primary'} disabled={busy}>{children}</button> }

function Workspace({ role, screen, user, run, busy, refreshKey, emergencyContext, rideTarget, clearFieldErrors }) {
  if (role === 'ADMIN') return <AdminWorkspace screen={screen} run={run} busy={busy} refreshKey={refreshKey} />
  if (role === 'DRIVER') return <DriverWorkspace screen={screen} user={user} run={run} busy={busy} refreshKey={refreshKey} emergencyContext={emergencyContext} clearFieldErrors={clearFieldErrors} />
  return <PassengerWorkspace screen={screen} user={user} run={run} busy={busy} refreshKey={refreshKey} rideTarget={rideTarget} />
}

function useLoad(loader, dependencies) {
  const [state, setState] = useState({ data: null, loading: true, error: '', status: null })
  useEffect(() => {
    let active = true
    setState((old) => ({ ...old, loading: true, error: '' }))
    loader().then((data) => { if (active) setState({ data, loading: false, error: '', status: null }) }).catch((error) => { if (active) setState({ data: null, loading: false, error: error.message, status: error.status || null }) })
    return () => { active = false }
    // callers pass stable endpoint and refresh keys
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, dependencies)
  return state
}

function Page({ title, intro, children }) { return <section className="page"><div className="page-heading"><h2>{title}</h2>{intro && <p>{intro}</p>}</div>{children}</section> }
function Card({ title, aside, children, className = '' }) { return <article className={`card ${className}`}><div className="card-heading"><h3>{title}</h3>{aside}</div>{children}</article> }
function Empty({ text = 'Nothing to show yet.' }) { return <div className="empty-state"><span>○</span><p>{text}</p></div> }
function Loading({ error }) { return <p className={error ? 'inline-error' : 'muted'}>{error || 'Loading current information…'}</p> }
function DataList({ data, empty, children, loading = false }) { const rows = unwrapList(data); if (loading && data == null) return <Loading />; return rows.length ? <div className="data-list">{rows.map((row, index) => <div key={row.id || index}>{children(row)}</div>)}</div> : <Empty text={empty} /> }
function Status({ value }) { return <span className={`status status-${String(value || 'unknown').toLowerCase()}`}>{label(value || 'Unknown')}</span> }

function PassengerWorkspace({ screen, user, run, busy, refreshKey, rideTarget }) {
  const rides = useLoad(() => apiAll('/rides/'), [refreshKey])
  const activeRide = unwrapList(rides.data).find((ride) => !['COMPLETED', 'CANCELLED'].includes(ride.status)) || null
  if (screen === 'request') return <RideRequest run={run} busy={busy} activeRide={activeRide} ridesLoading={rides.loading} />
  if (screen === 'rides') return <PassengerRides run={run} busy={busy} refreshKey={refreshKey} rideTarget={rideTarget} />
  if (screen === 'safety') return <PassengerSafety run={run} busy={busy} refreshKey={refreshKey} />
  if (screen === 'notifications') return <Notifications run={run} refreshKey={refreshKey} role="PASSENGER" />
  if (screen === 'settings') return <Settings user={user} run={run} busy={busy} />
  return <Page title={`Good day${user.full_name ? `, ${user.full_name.split(' ')[0]}` : ''}`} intro="Your trip details and ride status come from the CholoShare service.">
    <div className="summary-grid"><Metric title="Account" value={label(user.account_status || 'Active')} detail="Server-confirmed profile" /><Metric title="Recent requests" value={unwrapList(rides.data).length} detail={rides.loading ? 'Loading' : 'Visible to your account'} /><Metric title="Role" value="Passenger" detail="Ride service" /></div>
    <div className="split-grid"><Card title="Your latest rides"><DataList data={rides.data} loading={rides.loading} empty={rides.error || 'Your ride requests will appear here.'}>{(ride) => <RideRow ride={ride} onOpen={() => window.dispatchEvent(new CustomEvent('navigate', { detail: 'rides' }))} />}</DataList></Card><Card title="Start with a ride"><p>Choose pickup and destination, preview the provider route, then send a request. Fare and matching are confirmed by the service.</p><a className="primary link-button" href="#request" onClick={(e) => { e.preventDefault(); window.dispatchEvent(new CustomEvent('navigate', { detail: 'request' })) }}>Request a ride</a></Card></div>
  </Page>
}

function Metric({ title, value, detail }) { return <article className="metric"><span>{title}</span><strong>{value}</strong><small>{detail}</small></article> }
function RideRow({ ride, onOpen }) { return <button className="list-row" onClick={onOpen}><span><strong>Ride #{ride.id}</strong><small>{date(ride.requested_at)}</small></span><Status value={ride.status} /><b>{money(fareAmount(ride.fare))}</b></button> }

function RideRequest({ run, busy, activeRide, ridesLoading }) {
  const serviceArea = useLoad(() => api('/locations/service-area/'), [])
  const [form, setForm] = useState({ pickupQuery: '', destQuery: '', pickup: null, destination: null, seats: 1, vehicle_preference: 'ANY', ac_preference: 'NOT_APPLICABLE', payment_method: 'CASH', share_phone: false })
  const [results, setResults] = useState({ pickup: [], destination: [] })
  const [route, setRoute] = useState(null)
  const [fareEstimate, setFareEstimate] = useState(null)
  const [providerError, setProviderError] = useState('')
  const [searched, setSearched] = useState({ pickup: false, destination: false })
  const [searching, setSearching] = useState({ pickup: false, destination: false })
  const [activeTarget, setActiveTarget] = useState(null)
  const [reviewing, setReviewing] = useState(false)
  const submitInFlight = useRef(false)
  const autocompleteRequest = useRef({ pickup: 0, destination: 0 })
  const [requestResult, setRequestResult] = useState(null)
  const [showRequestResult, setShowRequestResult] = useState(false)
  const displayedRide = requestResult?.id && String(requestResult.id) === String(activeRide?.id) ? requestResult : requestResult || activeRide
  const requestActive = Boolean(displayedRide && !['COMPLETED', 'CANCELLED'].includes(displayedRide.status))
  useEffect(() => {
    if (activeRide && !requestResult) { setRequestResult(activeRide); setShowRequestResult(true) }
  }, [activeRide?.id, requestResult])
  const patch = (key, value) => {
    setReviewing(false)
    setShowRequestResult(false)
    if (key === 'pickupQuery') { setRoute(null); setFareEstimate(null); setForm((old) => ({ ...old, pickupQuery: value, pickup: null })); return }
    if (key === 'destQuery') { setRoute(null); setFareEstimate(null); setForm((old) => ({ ...old, destQuery: value, destination: null })); return }
    if (key === 'pickup' || key === 'destination') { setRoute(null); setFareEstimate(null) }
    setForm((old) => ({ ...old, [key]: value }))
  }
  useEffect(() => {
    const query = form.pickupQuery.trim()
    const requestId = ++autocompleteRequest.current.pickup
    if (form.pickup || query.length < 3) {
      setResults((old) => ({ ...old, pickup: [] }))
      setSearching((old) => ({ ...old, pickup: false }))
      setSearched((old) => ({ ...old, pickup: false }))
      return undefined
    }
    setResults((old) => ({ ...old, pickup: [] }))
    setSearching((old) => ({ ...old, pickup: true }))
    setSearched((old) => ({ ...old, pickup: true }))
    const timer = window.setTimeout(async () => {
      try {
        const data = await api(`/locations/search/?q=${encodeURIComponent(query)}`)
        if (autocompleteRequest.current.pickup === requestId) setResults((old) => ({ ...old, pickup: unwrapList(data) }))
      } catch {
        if (autocompleteRequest.current.pickup === requestId) setResults((old) => ({ ...old, pickup: [] }))
      } finally {
        if (autocompleteRequest.current.pickup === requestId) setSearching((old) => ({ ...old, pickup: false }))
      }
    }, 500)
    return () => {
      window.clearTimeout(timer)
      if (autocompleteRequest.current.pickup === requestId) autocompleteRequest.current.pickup += 1
    }
  }, [form.pickupQuery, form.pickup])

  useEffect(() => {
    const query = form.destQuery.trim()
    const requestId = ++autocompleteRequest.current.destination
    if (form.destination || query.length < 3) {
      setResults((old) => ({ ...old, destination: [] }))
      setSearching((old) => ({ ...old, destination: false }))
      setSearched((old) => ({ ...old, destination: false }))
      return undefined
    }
    setResults((old) => ({ ...old, destination: [] }))
    setSearching((old) => ({ ...old, destination: true }))
    setSearched((old) => ({ ...old, destination: true }))
    const timer = window.setTimeout(async () => {
      try {
        const data = await api(`/locations/search/?q=${encodeURIComponent(query)}`)
        if (autocompleteRequest.current.destination === requestId) setResults((old) => ({ ...old, destination: unwrapList(data) }))
      } catch {
        if (autocompleteRequest.current.destination === requestId) setResults((old) => ({ ...old, destination: [] }))
      } finally {
        if (autocompleteRequest.current.destination === requestId) setSearching((old) => ({ ...old, destination: false }))
      }
    }, 500)
    return () => {
      window.clearTimeout(timer)
      if (autocompleteRequest.current.destination === requestId) autocompleteRequest.current.destination += 1
    }
  }, [form.destQuery, form.destination])
  useEffect(() => {
    if (!requestResult?.id || ['COMPLETED', 'CANCELLED'].includes(requestResult.status)) return undefined
    let active = true
    const refreshRide = () => api(`/rides/${requestResult.id}/`).then((data) => { if (active) setRequestResult(data) }).catch(() => {})
    refreshRide()
    const timer = window.setInterval(refreshRide, 5000)
    return () => { active = false; window.clearInterval(timer) }
  }, [requestResult?.id, requestResult?.status])
  const search = async (which) => {
    const query = which === 'pickup' ? form.pickupQuery : form.destQuery
    const requestId = ++autocompleteRequest.current[which]
    setSearching((old) => ({ ...old, [which]: true }))
    setSearched((old) => ({ ...old, [which]: false }))
    const data = await run(() => api(`/locations/search/?q=${encodeURIComponent(query)}`))
    if (autocompleteRequest.current[which] !== requestId) return
    setSearching((old) => ({ ...old, [which]: false }))
    if (data) { setResults((old) => ({ ...old, [which]: unwrapList(data) })); setSearched((old) => ({ ...old, [which]: true })); setProviderError('') }
  }
  const setPoint = (which, point) => { setProviderError(''); patch(which, point); setRoute(null); setFareEstimate(null) }
  const pickOnMap = useCallback(async (which, latitude, longitude) => {
    setPoint(which, { latitude, longitude, label: '' })
    setActiveTarget(null)
    try {
      const place = await api(`/locations/reverse-geocode/?latitude=${latitude}&longitude=${longitude}`)
      setPoint(which, { ...place, label: place.label || '' })
      setProviderError('')
    } catch {
      setProviderError('Address lookup is unavailable. The map coordinates were kept.')
    }
  }, [])
  const preview = async () => {
    if (!form.pickup || !form.destination) return
    const data = await run(async () => {
      const pickup = { latitude: form.pickup.latitude, longitude: form.pickup.longitude }
      const destination = { latitude: form.destination.latitude, longitude: form.destination.longitude }
      const [routePreview, estimate] = await Promise.all([
        api('/locations/route-preview/', { method: 'POST', body: { origin: pickup, destination } }),
        api('/rides/fare-estimate/', { method: 'POST', body: { pickup, destination } }),
      ])
      return { routePreview, estimate }
    })
    if (data) { setRoute(data.routePreview); setFareEstimate(data.estimate); return data }
    return null
  }
  const submit = async (event) => {
    event.preventDefault()
    if (requestResult && !['COMPLETED', 'CANCELLED'].includes(requestResult.status)) return
    if (!form.pickup || !form.destination) { setProviderError('Select a pickup and destination from location search results.'); return }
    if (!reviewing) {
      if (!fareEstimate) {
        const previewed = await preview()
        if (!previewed) return
      }
      setReviewing(true)
      return
    }
    if (submitInFlight.current) return
    submitInFlight.current = true
    run(() => api('/rides/', { method: 'POST', body: { pickup: { latitude: form.pickup.latitude, longitude: form.pickup.longitude, address: form.pickup.label }, destination: { latitude: form.destination.latitude, longitude: form.destination.longitude, address: form.destination.label }, seats: Number(form.seats), vehicle_preference: form.vehicle_preference, ac_preference: form.vehicle_preference === 'PRIVATE_CAR' ? form.ac_preference : 'NOT_APPLICABLE', pool_preference: 'ANY', payment_method: form.payment_method, share_phone: form.share_phone } }), 'Ride request submitted. The server will confirm matching and fare.').then(async (result) => { if (result) { setReviewing(false); setShowRequestResult(true); try { setRequestResult(await api(`/rides/${result.id}/`)) } catch { setRequestResult(result) } } }).finally(() => { submitInFlight.current = false })
  }
  return <Page title="Request a ride" intro="Choose your pickup and destination, preview the route, then send your request.">
    {ridesLoading && <p className="muted" role="status">Checking for an active ride request…</p>}
    <form onSubmit={submit} className="ride-request-form">
      <div className="ride-top-grid">
        <div className="ride-location-stack">
          <Card title="Pickup" className="ride-location-card">
            <div className="ride-search-row"><Field label="Search pickup" value={form.pickupQuery} onChange={(v) => patch('pickupQuery', v)} placeholder="Search a place" /><button type="button" className="ride-clear" aria-label="Clear pickup" onClick={() => patch('pickupQuery', '')} disabled={!form.pickupQuery}>×</button><button type="button" className="secondary ride-search-button" onClick={() => search('pickup')} disabled={busy}>{searching.pickup ? 'Searching…' : 'Search'}</button></div>
            {form.pickup && <div className="ride-selected-place"><i className="pickup-dot" /><strong>{form.pickup.label || `${form.pickup.latitude.toFixed(5)}, ${form.pickup.longitude.toFixed(5)}`}</strong></div>}
            {!form.pickup && <PlaceResults rows={results.pickup} onSelect={(point) => setPoint('pickup', point)} selected={form.pickup} searched={searched.pickup} searching={searching.pickup} />}
          </Card>
          <Card title="Destination" className="ride-location-card">
            <div className="ride-search-row"><Field label="Search destination" value={form.destQuery} onChange={(v) => patch('destQuery', v)} placeholder="Search a place" /><button type="button" className="ride-clear" aria-label="Clear destination" onClick={() => patch('destQuery', '')} disabled={!form.destQuery}>×</button><button type="button" className="secondary ride-search-button" onClick={() => search('destination')} disabled={busy}>{searching.destination ? 'Searching…' : 'Search'}</button></div>
            {form.destination && <div className="ride-selected-place"><i className="destination-dot" /><strong>{form.destination.label || `${form.destination.latitude.toFixed(5)}, ${form.destination.longitude.toFixed(5)}`}</strong></div>}
            {!form.destination && <PlaceResults rows={results.destination} onSelect={(point) => setPoint('destination', point)} selected={form.destination} searched={searched.destination} searching={searching.destination} />}
          </Card>
          {providerError && <p className="inline-error" role="alert">{providerError}</p>}
          <Card title="Map and route preview" className="ride-route-card">
            <div className="ride-route-actions"><button type="button" className={activeTarget === 'pickup' ? 'primary' : 'secondary'} onClick={() => setActiveTarget('pickup')}>Place pickup marker</button><button type="button" className={activeTarget === 'destination' ? 'primary' : 'secondary'} onClick={() => setActiveTarget('destination')}>Place destination</button></div>
            <div className="ride-mini-map"><MapPicker pickup={form.pickup} destination={form.destination} serviceArea={serviceArea.data?.geometry} geometry={route?.geometry} activeTarget={activeTarget} onPick={pickOnMap} /></div>
            <div className="ride-route-summary"><span aria-hidden="true">🚘</span><div><strong>{route ? `${(route.distance_m / 1000).toFixed(1)} km` : 'Route preview'}</strong><small>{route ? `${Math.round((route.duration_s || 0) / 60)} min estimated` : 'Choose both locations'}</small></div><i /><div><small>Estimated fare</small><strong>{fareEstimate ? money(fareEstimate.solo_fare_poisha) : '—'}</strong></div></div>
            {route && <p className="ride-route-note">{serviceArea.data?.phase === 'PHASE1' ? 'Route distance is informational; fare and matching use the configured corridor.' : 'Route distance and estimate are provided by the service.'}</p>}
            <button type="button" className="secondary ride-preview-button" onClick={preview} disabled={busy || !form.pickup || !form.destination}>Preview route and fare</button>
          </Card>
        </div>
        <Card title="Map" className="ride-main-map-card"><div className="ride-map-topline"><span>{activeTarget ? `Click the map to place ${activeTarget}` : 'Pickup and destination route'}</span><button type="button" className="ride-map-locate" title="Select map pickup" onClick={() => setActiveTarget(activeTarget ? null : 'pickup')}>◎</button></div><MapPicker pickup={form.pickup} destination={form.destination} serviceArea={serviceArea.data?.geometry} geometry={route?.geometry} activeTarget={activeTarget} onPick={pickOnMap} /><div className="ride-map-legend"><span><i className="pickup-dot" />Pickup</span><span><i className="destination-dot" />Destination</span><span className="ride-map-help">Choose a marker button, then click the map</span></div></Card>
      </div>
      <Card title="Choose a ride option" className="ride-vehicle-card"><div className="ride-vehicle-grid" role="group" aria-label="Vehicle preference">{RIDE_VEHICLES.map((vehicle) => <button type="button" key={vehicle.value} className={`ride-vehicle-option${form.vehicle_preference === vehicle.value ? ' selected' : ''}`} aria-pressed={form.vehicle_preference === vehicle.value} onClick={() => { patch('vehicle_preference', vehicle.value); patch('ac_preference', vehicle.value === 'PRIVATE_CAR' ? 'ANY' : 'NOT_APPLICABLE'); if (vehicle.value === 'BIKE') patch('seats', 1) }}><span className="ride-vehicle-icon" aria-hidden="true">{vehicle.icon}</span><strong>{vehicle.label}</strong><small>{vehicle.detail}</small></button>)}</div></Card>
      <div className="ride-bottom-grid">
        <Card title="Ride preferences" className="ride-preferences-card"><div className="ride-preference-fields"><Select label="Seats" value={String(form.seats)} onChange={(v) => patch('seats', v)} options={form.vehicle_preference === 'BIKE' ? ['1'] : ['1', '2', '3']} /><Select label="Vehicle preference" value={form.vehicle_preference} onChange={(v) => { patch('vehicle_preference', v); patch('ac_preference', v === 'PRIVATE_CAR' ? 'ANY' : 'NOT_APPLICABLE'); if (v === 'BIKE') patch('seats', 1) }} options={['ANY', 'PRIVATE_CAR', 'CNG', 'LEGUNA', 'BIKE', 'RICKSHAW']} />{form.vehicle_preference === 'PRIVATE_CAR' && <Select label="Air conditioning" value={form.ac_preference} onChange={(v) => patch('ac_preference', v)} options={['ANY', 'AC', 'NON_AC']} />}<Select label="Payment method" value={form.payment_method} onChange={(v) => patch('payment_method', v)} options={['CASH', 'BKASH', 'NAGAD']} /></div><label className="check-field ride-share-phone"><input type="checkbox" checked={form.share_phone} onChange={(e) => patch('share_phone', e.target.checked)} /> Share my phone with the assigned Driver during the eligible trip</label><p className="fine-print">Pool preference is fixed to the service-supported “ANY” option.</p></Card>
        {reviewing && <Card title="Review your request" className="ride-review-card"><InfoRows data={{ pickup: form.pickup?.label || `${form.pickup?.latitude}, ${form.pickup?.longitude}`, destination: form.destination?.label || `${form.destination?.latitude}, ${form.destination?.longitude}`, distance_m: fareEstimate?.distance_m, solo_fare_poisha: fareEstimate?.solo_fare_poisha, seats: form.seats, vehicle_preference: form.vehicle_preference, ac_preference: form.vehicle_preference === 'PRIVATE_CAR' ? form.ac_preference : null, payment_method: form.payment_method, share_phone: form.share_phone }} /><p className="inline-note">The solo estimate follows current fare rules. Final fare and matching are confirmed by CholoShare when the request is created.</p><button type="button" className="secondary" onClick={() => setReviewing(false)}>Edit request</button></Card>}
        <Card title="Submit request" className="ride-submit-card"><p>The service validates the configured service area and confirms fare and trip status.</p>{serviceArea.data?.phase === 'PHASE1' && serviceArea.data.zones?.length > 0 && <p className="fine-print">Configured zone centers: {serviceArea.data.zones.map((zone) => zone.id).join(', ')}. Each point must be within {serviceArea.data.maximum_snap_distance_metres} m of a configured center.</p>}{serviceArea.error && <p className="inline-note">Service area information is unavailable. Configure it before submitting a ride request.</p>}{requestActive && <p className="inline-note">An active ride request already exists for this account.</p>}<Submit busy={busy || requestActive}>{requestActive ? 'Ride in progress' : reviewing ? 'Confirm and send request' : 'Review request'}</Submit></Card>
      </div>
    </form>
    {showRequestResult && displayedRide && <Card title="Request submitted"><p>Ride #{displayedRide.id} is {label(displayedRide.status)}. {displayedRide.fare?.final_poisha != null && <>Your current fare is {money(displayedRide.fare.final_poisha)}. </>}The status and fare reflect the latest response from the service.</p><button type="button" className="secondary" onClick={() => window.dispatchEvent(new CustomEvent('navigate', { detail: 'rides' }))}>View trip status</button></Card>}
  </Page>

}

function PlaceResults({ rows, onSelect, selected, searched, searching }) {
  if (!searched) return null
  if (searching && !rows.length) return <div className="place-results"><div className="place-loading">Searching suggestions?</div></div>
  if (!rows.length) return <Empty text="No matching places found." />
  return <div className="place-results">{rows.map((row, i) => <button type="button" className={selected?.label === row.label ? 'place selected' : 'place'} onClick={() => onSelect(row)} key={`${row.label}-${i}`}><strong>{row.label}</strong><small>{row.latitude.toFixed(5)}, {row.longitude.toFixed(5)}</small></button>)}</div>
}

function PassengerRides({ run, busy, refreshKey, rideTarget }) {
  const state = useLoad(() => apiAll('/rides/'), [refreshKey])
  const [detail, setDetail] = useState(null)
  const [payment, setPayment] = useState('CASH')
  const [reason, setReason] = useState('')
  useEffect(() => {
    if (!detail?.id) return undefined
    let active = true
    api(`/rides/${detail.id}/`).then((fresh) => { if (active) setDetail(fresh) }).catch(() => {})
    return () => { active = false }
  }, [refreshKey, detail?.id])
  const view = useCallback(async (id) => { const data = await run(() => api(`/rides/${id}/`)); if (data) { setDetail(data); setPayment(data.payment_method || 'CASH') } }, [run])
  useEffect(() => { if (rideTarget?.id) view(rideTarget.id) }, [rideTarget?.id, rideTarget?.nonce, view])
  return <Page title="Trips & history" intro="Your server-visible rides, current state and fare snapshot."><Card title="Ride requests"><DataList data={state.data} loading={state.loading} empty={state.error || 'No ride requests yet.'}>{(ride) => <RideRow ride={ride} onOpen={() => view(ride.id)} />}</DataList></Card>{detail && <div className="split-grid detail-grid"><Card title={`Ride #${detail.id}`}><InfoRows data={detail} exclude={['pickup', 'destination', 'pickup_latitude', 'pickup_longitude', 'destination_latitude', 'destination_longitude', 'locations_cleared_at', 'complaint_pool_ids', 'pending_completion_proposal_id', 'emergency_reports']} />{detail.locations_cleared_at && <p className="inline-note" role="status">Exact pickup and destination coordinates and addresses were cleared {date(detail.locations_cleared_at)}.</p>}{detail.status === 'INTERRUPTED' && <div className="inline-note" role="status"><strong>Trip interrupted.</strong><p>If anyone is in immediate danger, contact your local emergency services.</p>{detail.emergency_reports?.length > 0 && <p>Reported emergency categories: {detail.emergency_reports.map((report) => label(report.category)).join(', ')}.</p>}</div>}{detail.completion_proposal_status === 'PENDING' && detail.pending_completion_proposal_id && <button className="secondary sub-form" disabled={busy} onClick={() => run(() => api(`/emergency-completion-proposals/${detail.pending_completion_proposal_id}/confirm/`, { method: 'POST', body: {} }), 'Completion proposal response recorded.').then((result) => { if (result) view(detail.id) })}>Confirm proposed completion</button>}<div className="action-row">{['REQUESTED', 'MATCHED', 'ACCEPTED', 'DRIVER_ARRIVED', 'INTERRUPTED'].includes(detail.status) && <form onSubmit={(e) => { e.preventDefault(); run(() => api(`/rides/${detail.id}/cancel/`, { method: 'POST', body: reason ? { reason } : {} }), 'Cancellation request sent.').then((result) => { if (result) view(detail.id) }) }}><Field label="Cancellation reason (optional)" value={reason} onChange={setReason} /><Submit busy={busy} secondary>Cancel ride</Submit></form>}</div></Card><Card title="Trip locations and payment">{detail.driver?.location && <MapPicker driver={detail.driver.location} pickup={detail.pickup} destination={detail.destination} />} {detail.eta && <p className="inline-note">{detail.eta.kind === 'PICKUP' ? `Pickup ETA: about ${detail.eta.minutes} minutes` : `Destination ETA: about ${detail.eta.minutes} minutes`}. Estimates update with the driver's location.</p>}{detail.status === 'DRIVER_ARRIVED' && <p className="inline-note">Your Driver has arrived at pickup.</p>}{['ACCEPTED', 'STARTED'].includes(detail.status) && !detail.eta && <p className="muted">ETA is temporarily unavailable. The trip can continue normally.</p>}<p>{detail.pickup?.address || detail.pickup_address || 'Pickup location is not available.'}</p><p>↓</p><p>{detail.destination?.address || detail.destination_address || 'Destination is not available.'}</p><p>Fare: <strong>{money(fareAmount(detail.fare))}</strong></p>{detail.status !== 'CANCELLED' && detail.fare?.payment_status !== 'PAID' ? <form onSubmit={(e) => { e.preventDefault(); run(() => api(`/rides/${detail.id}/payment-method/`, { method: 'PATCH', body: { payment_method: payment } }), 'Payment preference updated.').then((result) => { if (result) view(detail.id) }) }}><Select label="Payment method" value={payment} onChange={setPayment} options={['CASH', 'BKASH', 'NAGAD']} /><Submit busy={busy} secondary>Update payment method</Submit></form> : <p className="muted">Payment method is locked because this ride is cancelled or paid.</p>}</Card></div>}</Page>
}

function PassengerSafety({ run, busy, refreshKey }) {
  const reports = useLoad(() => apiAll('/complaints/mine/'), [refreshKey])
  const rides = useLoad(() => apiAll('/rides/'), [refreshKey])
  const [reportId, setReportId] = useState('')
  const [report, setReport] = useState(null)
  const [selectedRideId, setSelectedRideId] = useState('')
  const [selectedPoolId, setSelectedPoolId] = useState('')
  const [complaintPoolIds, setComplaintPoolIds] = useState([])
  const [loadingComplaintPools, setLoadingComplaintPools] = useState(false)
  const [complaint, setComplaint] = useState({ category: 'UNSAFE_DRIVING', description: '' })
  const [reportLoading, setReportLoading] = useState(false)

  const chooseRide = async (rideId) => {
    setSelectedRideId(rideId)
    setSelectedPoolId('')
    setComplaintPoolIds([])
    if (!rideId) return
    setLoadingComplaintPools(true)
    const detail = await run(() => api(`/rides/${rideId}/`))
    if (detail) setComplaintPoolIds(detail.complaint_pool_ids || [])
    setLoadingComplaintPools(false)
  }

  const submitComplaint = async (event) => {
    event.preventDefault()
    const data = await run(() => api('/complaints/', {
      method: 'POST',
      body: {
        ride_id: selectedRideId,
        pool_id: selectedPoolId,
        category: complaint.category,
        description: complaint.description,
      },
    }), 'Complaint submitted.')
    if (data) {
      setSelectedRideId('')
      setSelectedPoolId('')
      setComplaintPoolIds([])
      setComplaint({ category: 'UNSAFE_DRIVING', description: '' })
    }
  }

  const loadEmergency = async (event) => {
    event.preventDefault()
    setReportLoading(true)
    const data = await run(() => api(`/emergencies/${reportId}/`))
    if (data) setReport(data)
    setReportLoading(false)
  }

  const rideRows = unwrapList(rides.data)
  return <Page title="Safety & complaints" intro="Emergency and complaint records are managed by the service. Only the relevant trip participants can access trip actions.">
    <Card title="File a complaint">
      <p>Choose one of your rides and its historical pool. The service checks eligibility and identifies the Driver.</p>
      {rides.error && <p className="inline-error">Ride history could not be loaded: {rides.error}</p>}
      <form onSubmit={submitComplaint}>
        <Select label="Ride" value={selectedRideId} onChange={chooseRide} options={['', ...rideRows.map((row) => String(row.id))]} />
        <Select label="Trip pool" value={selectedPoolId} onChange={setSelectedPoolId} options={['', ...complaintPoolIds]} />
        {loadingComplaintPools && <p className="muted">Loading ride details...</p>}
        {!loadingComplaintPools && selectedRideId && complaintPoolIds.length === 0 && <p className="inline-note">No assigned Driver history is available for this ride.</p>}
        <Select label="Category" value={complaint.category} onChange={(value) => setComplaint({ ...complaint, category: value })} options={['RUDE_OR_INAPPROPRIATE_BEHAVIOUR', 'UNSAFE_DRIVING', 'OVERCHARGING', 'HARASSMENT', 'PICKUP_RELATED_ISSUE', 'OTHER']} />
        <TextArea label="Description (optional)" value={complaint.description} onChange={(value) => setComplaint({ ...complaint, description: value })} />
        <Submit busy={busy || rides.loading || loadingComplaintPools || !selectedRideId || !selectedPoolId}>Submit complaint</Submit>
      </form>
    </Card>
    <Card title="Your complaints">
      <DataList data={reports.data} loading={reports.loading} empty={reports.error || 'No complaints are visible for your account.'}>
        {(row) => <div className="list-row static"><span><strong>Complaint #{row.id} - Ride #{row.ride_id}</strong><small>{label(row.category)} - {date(row.created_at)}</small></span><Status value={row.status} /></div>}
      </DataList>
    </Card>
    <Card title="Emergency report details">
      <p>Open an emergency report only if you have its ID. Sensitive incident details remain restricted to authorized participants and Admin workflows.</p>
      <form className="inline-form" onSubmit={loadEmergency}><Field label="Report ID" value={reportId} onChange={setReportId} required /><Submit busy={busy || reportLoading} secondary>View authorized report</Submit></form>
      {report && <InfoRows data={report} />}
    </Card>
  </Page>
}

function DriverWorkspace({ screen, user, run, busy, refreshKey, emergencyContext, clearFieldErrors }) {
  const pools = useLoad(() => api('/pools/assigned/?limit=20'), [refreshKey])
  const vehicle = useLoad(() => api('/vehicles/me/'), [refreshKey])
  if (screen === 'vehicle') return <DriverVehicle run={run} busy={busy} refreshKey={refreshKey} clearFieldErrors={clearFieldErrors} />
  if (screen === 'availability') return <DriverAvailability run={run} busy={busy} user={user} refreshKey={refreshKey} />
  if (screen === 'pools') return <DriverPools run={run} busy={busy} refreshKey={refreshKey} />
  if (screen === 'earnings') return <DriverEarnings run={run} refreshKey={refreshKey} />
  if (screen === 'safety') return <DriverSafety run={run} busy={busy} refreshKey={refreshKey} emergencyContext={emergencyContext} />
  if (screen === 'notifications') return <Notifications run={run} refreshKey={refreshKey} role="DRIVER" />
  if (screen === 'settings') return <Settings user={user} run={run} busy={busy} />
  return <Page title={`Welcome${user.full_name ? `, ${user.full_name.split(' ')[0]}` : ''}`} intro="Your assigned pool and online availability are controlled by the service."><div className="summary-grid"><Metric title="Availability" value={label(user.availability || 'Not reported')} detail="Set location to go online" /><Metric title="Vehicle" value={vehicle.data?.vehicle_type ? label(vehicle.data.vehicle_type) : vehicle.loading ? 'Loading' : 'Not registered'} detail={vehicle.data ? `Capacity ${vehicle.data.capacity}` : vehicle.error || 'Register a vehicle to continue'} /><Metric title="Active pools" value={pools.loading ? 'Loading' : unwrapList(pools.data).length} detail={pools.error || 'Assigned to your account'} /></div><Card title="Assigned pools"><DataList data={pools.data} loading={pools.loading} empty={pools.error || 'No assigned pools right now.'}>{(pool) => <PoolRow pool={pool} open={() => window.dispatchEvent(new CustomEvent('navigate', { detail: 'pools' }))} />}</DataList></Card></Page>
}

function DriverVehicle({ run, busy, refreshKey, clearFieldErrors }) {
  const vehicle = useLoad(() => api('/vehicles/me/'), [refreshKey])
  const [draft, setDraft] = useState(null)
  const form = draft || vehicle.data || { vehicle_type: 'PRIVATE_CAR', model_name: '', capacity: 4, ac_type: 'AC' }
  const updateForm = (patch) => {
    setDraft((current) => ({ ...(current || vehicle.data || { vehicle_type: 'PRIVATE_CAR', model_name: '', capacity: 4, ac_type: 'AC' }), ...patch }))
    clearFieldErrors(Object.keys(patch))
  }
  return <Page title="Vehicle" intro="Register one vehicle or update its editable details. Suspended vehicles cannot be edited."><div className="split-grid"><Card title="Current registered vehicle">{vehicle.error ? <p>{vehicle.error}</p> : vehicle.loading ? <Loading /> : vehicle.data && <><InfoRows data={vehicle.data} />{vehicle.data.status === 'SUSPENDED' ? <p className="inline-note">This vehicle is suspended and cannot be edited.</p> : <form onSubmit={(e) => { e.preventDefault(); const modelName = submittedModelName(e.currentTarget) || vehicle.data.model_name; run(() => api('/vehicles/me/', { method: 'PATCH', body: { model_name: modelName, vehicle_type: form.vehicle_type, capacity: Number(form.capacity), ac_type: form.ac_type } }), 'Vehicle details updated.') }}><Select label="Vehicle type" value={form.vehicle_type} onChange={(v) => updateForm({ vehicle_type: v, capacity: VEHICLE_CAPACITY[v][0], ac_type: v === 'PRIVATE_CAR' ? 'AC' : 'NOT_APPLICABLE' })} options={['PRIVATE_CAR', 'CNG', 'LEGUNA', 'BIKE', 'RICKSHAW']} /><Field label="Model name" name="model_name" value={form.model_name} onChange={(v) => updateForm({ model_name: v })} /><Field label="Capacity" type="number" min={VEHICLE_CAPACITY[form.vehicle_type][0]} max={VEHICLE_CAPACITY[form.vehicle_type][1]} value={String(form.capacity)} onChange={(v) => updateForm({ capacity: v })} /><Select label="AC type" value={form.ac_type} onChange={(v) => updateForm({ ac_type: v })} options={form.vehicle_type === 'PRIVATE_CAR' ? ['AC', 'NON_AC'] : ['NOT_APPLICABLE']} /><Submit busy={busy} secondary>Save vehicle</Submit></form>}</>}</Card>{vehicle.status === 404 && <Card title="Register a vehicle"><p>Registration is available when no vehicle is currently associated with this Driver.</p><form onSubmit={(e) => { e.preventDefault(); const modelName = submittedModelName(e.currentTarget); run(() => api('/vehicles/', { method: 'POST', body: { ...form, model_name: modelName, capacity: Number(form.capacity) } }), 'Vehicle registered.') }}><Select label="Vehicle type" value={form.vehicle_type} onChange={(v) => updateForm({ vehicle_type: v, capacity: VEHICLE_CAPACITY[v][0], ac_type: v === 'PRIVATE_CAR' ? 'AC' : 'NOT_APPLICABLE' })} options={['PRIVATE_CAR', 'CNG', 'LEGUNA', 'BIKE', 'RICKSHAW']} /><Field label="Model name" name="model_name" value={form.model_name} onChange={(v) => updateForm({ model_name: v })} /><Field label="Capacity" type="number" min={VEHICLE_CAPACITY[form.vehicle_type][0]} max={VEHICLE_CAPACITY[form.vehicle_type][1]} value={String(form.capacity)} onChange={(v) => updateForm({ capacity: v })} required /><Select label="AC type" value={form.ac_type} onChange={(v) => updateForm({ ac_type: v })} options={form.vehicle_type === 'PRIVATE_CAR' ? ['AC', 'NON_AC'] : ['NOT_APPLICABLE']} /><Submit busy={busy}>Register vehicle</Submit></form></Card>}</div></Page>
}

function DriverAvailability({ run, busy, user, refreshKey }) {
  const [coords, setCoords] = useState({ latitude: '', longitude: '' })
  const [reason, setReason] = useState('')
  const [permissionGranted, setPermissionGranted] = useState(false)
  const vehicle = useLoad(() => api('/vehicles/me/'), [refreshKey])
  const pools = useLoad(() => apiAll('/pools/assigned/'), [refreshKey])
  const canGoOnline = user.account_status === 'ACTIVE' && !user.is_suspended && user.phone_verified && vehicle.data?.status === 'ACTIVE'
  const cannotGoOffline = unwrapList(pools.data).some((pool) => ['ACCEPTED', 'DRIVER_ARRIVED', 'STARTED', 'INTERRUPTED'].includes(pool.status))
  const useCurrentLocation = () => {
    if (!navigator.geolocation) { window.alert('This browser does not provide location access. Enter your current coordinates to continue.'); return }
    navigator.geolocation.getCurrentPosition((pos) => { setCoords({ latitude: String(pos.coords.latitude), longitude: String(pos.coords.longitude) }); setPermissionGranted(true) }, () => { setPermissionGranted(false); window.alert('Location permission is required to go online.') }, { enableHighAccuracy: true, maximumAge: 0, timeout: 10000 })
  }
  return <Page title="Availability" intro="Going online requires a current location permission and a registered eligible vehicle. Location is used for initial driver selection; active-trip GPS begins only after assignment."><Card title="Set driver availability"><div className="action-row"><button type="button" className="secondary" onClick={useCurrentLocation}>Allow location and get current position</button><span className="muted">Current status: {label(user.availability || 'Not reported')}</span></div><p className="muted">Vehicle readiness: {vehicle.loading ? 'Checking' : vehicle.error ? vehicle.error : `${label(vehicle.data?.status)} ${label(vehicle.data?.vehicle_type)}`}</p>{!user.phone_verified && <p className="inline-note">Verify your phone before going online.</p>}{cannotGoOffline && <p className="inline-note">You cannot go offline while holding an ACCEPTED, DRIVER_ARRIVED, STARTED or INTERRUPTED pool. You may resolve the active trip first.</p>}<form onSubmit={(e) => { e.preventDefault(); if (!permissionGranted || !canGoOnline || user.availability === 'ONLINE') return; run(() => api('/driver/availability/online/', { method: 'POST', body: { latitude: Number(coords.latitude), longitude: Number(coords.longitude) } }), 'Availability update sent.') }}><Field label="Latitude" type="number" step="any" value={coords.latitude} onChange={(v) => setCoords({ ...coords, latitude: v })} required readOnly /><Field label="Longitude" type="number" step="any" value={coords.longitude} onChange={(v) => setCoords({ ...coords, longitude: v })} required readOnly /><button className="primary" disabled={busy || !permissionGranted || !canGoOnline || user.availability === 'ONLINE'}>Go online</button></form><form className="sub-form" onSubmit={(e) => { e.preventDefault(); if (pools.loading || cannotGoOffline) return; run(() => api('/driver/availability/offline/', { method: 'POST', body: { reason } }), 'Availability update sent.') }}><Field label="Reason for going offline" value={reason} onChange={setReason} required /><Submit busy={busy || pools.loading || cannotGoOffline} secondary>Go offline</Submit></form></Card></Page>
}

function DriverTracking({ user, refreshKey }) {
  const [pools, setPools] = useState([])
  const lastSent = useRef(0)
  useEffect(() => {
    let active = true
    const load = async () => {
      try {
        const result = await api('/pools/assigned/?limit=50')
        if (active) setPools(unwrapList(result))
      } catch { if (active) setPools([]) }
    }
    load()
    if (user.availability === 'ONLINE') {
      const timer = window.setInterval(load, 15000)
      return () => { active = false; window.clearInterval(timer) }
    }
    return () => { active = false }
  }, [user.availability, refreshKey])

  const activePools = pools.filter((pool) => ['ACCEPTED', 'DRIVER_ARRIVED', 'STARTED', 'INTERRUPTED'].includes(pool.status))
  const activePoolIds = activePools.map((pool) => pool.id).join(',')
  useEffect(() => {
    if (user.availability === 'ONLINE' || !activePoolIds) return undefined
    const timer = window.setInterval(() => {
      api('/pools/assigned/?limit=50').then((result) => setPools(unwrapList(result))).catch(() => {})
    }, 15000)
    return () => window.clearInterval(timer)
  }, [user.availability, activePoolIds])
  useEffect(() => {
    if (!activePoolIds || !navigator.geolocation) return undefined
    let requesting = false
    const send = () => {
      if (requesting) return
      requesting = true
      navigator.geolocation.getCurrentPosition(async (position) => {
        const now = Date.now()
        if (position.coords.accuracy <= 100 && now - lastSent.current >= 4900) {
          lastSent.current = now
          await Promise.all(activePoolIds.split(',').map((poolId) => api(`/pools/${poolId}/location/`, {
            method: 'POST', body: {
              latitude: position.coords.latitude,
              longitude: position.coords.longitude,
              accuracy_m: position.coords.accuracy,
              sampled_at: new Date(position.timestamp).toISOString(),
            },
          }).catch(() => null)))
        }
        requesting = false
      }, () => { requesting = false }, { enableHighAccuracy: true, maximumAge: 0, timeout: 10000 })
    }
    send()
    const timer = window.setInterval(send, 5000)
    return () => window.clearInterval(timer)
  }, [activePoolIds])
  return null
}

function DriverPools({ run, busy, refreshKey }) {
  const state = useLoad(() => apiAll('/pools/assigned/'), [refreshKey])
  const [pool, setPool] = useState(null)
  const [members, setMembers] = useState(null)
  const [membersLoading, setMembersLoading] = useState(false)
  const [reason, setReason] = useState('')
  const [now, setNow] = useState(() => Date.now())

  useEffect(() => {
    if (pool?.status !== 'OPEN') return undefined
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [pool?.id, pool?.status])

  const open = async (row) => {
    const detail = await run(() => api(`/pools/${row.id}/`))
    if (detail) {
      setPool({ ...detail, id: row.id })
      setMembers(null)
      setReason('')
    }
  }
  const action = (endpoint, message, payload = {}) => run(
    () => api(endpoint, { method: 'POST', body: payload }), message,
  ).then((result) => { if (result && pool) open(pool) })
  const loadMembers = async () => {
    if (!pool) return
    setMembersLoading(true)
    const data = await run(() => api(`/pools/${pool.id}/members/?limit=50`))
    if (data) setMembers(unwrapList(data))
    setMembersLoading(false)
  }
  const refreshSelectedPool = async () => {
    if (!pool) return
    try {
      const detail = await api(`/pools/${pool.id}/`)
      setPool({ ...detail, id: pool.id })
      if (members) {
        const rows = await api(`/pools/${pool.id}/members/?limit=50`)
        setMembers(unwrapList(rows))
      }
    } catch { /* Keep the last server-confirmed details visible. */ }
  }

  useEffect(() => {
    if (pool) refreshSelectedPool()
  }, [refreshKey])

  const acceptanceDeadline = pool?.created_at ? new Date(pool.created_at).getTime() + 5 * 60_000 : 0
  const acceptanceOpen = pool?.status === 'OPEN' && now < acceptanceDeadline
  const remainingSeconds = Math.max(0, Math.ceil((acceptanceDeadline - now) / 1000))
  const respondBy = pool?.created_at ? new Date(acceptanceDeadline).toLocaleTimeString() : ''

  return <Page title="Assigned trips" intro="Review each assigned pool and accept or reject it within five minutes of pool creation.">
    <Card title="Assigned pools">
      <DataList data={state.data} loading={state.loading} empty={state.error || 'No pools currently assigned.'}>
        {(row) => <PoolRow pool={row} open={() => open(row)} />}
      </DataList>
    </Card>
    {pool && <div className="split-grid">
      <Card title={`Pool #${pool.id}`}>
        <InfoRows data={pool} />
        <p className="inline-note">{pool.seats_taken} of {pool.capacity_snapshot} seats occupied; {Math.max(0, pool.capacity_snapshot - pool.seats_taken)} remaining.</p>
        {pool.status === 'OPEN' && <p className="inline-note" role="status">
          {acceptanceOpen ? `${Math.floor(remainingSeconds / 60)}m ${remainingSeconds % 60}s left to accept or reject. Respond by ${respondBy}.` : `The five-minute response window ended at ${respondBy}.`}
        </p>}
        <button type="button" className="secondary" disabled={busy || membersLoading} onClick={loadMembers}>
          {membersLoading ? 'Loading trip members…' : 'Load trip members'}
        </button>
        {members && <DataList data={members} empty="No active members are visible.">
          {(member) => <div className="membership-card"><strong>Ride #{member.ride_id} · {member.passenger_name}</strong><small>{member.seats} seat(s) · Fare {money(member.fare?.final_poisha)} · {label(member.fare?.payment_status)}</small><small>Pickup: {member.pickup?.address || (member.pickup ? `${member.pickup.latitude}, ${member.pickup.longitude}` : 'Unavailable')}</small><small>Destination: {member.destination?.address || (member.destination ? `${member.destination.latitude}, ${member.destination.longitude}` : 'Unavailable')}</small>{member.passenger_phone_number && <small>Passenger phone: {member.passenger_phone_number}</small>}</div>}
        </DataList>}
        {pool.status === 'OPEN' && <div className="action-row">
          <button type="button" className="primary" disabled={busy || !acceptanceOpen} onClick={() => action(`/pools/${pool.id}/accept/`, 'Pool accepted.')}>
            Accept pool
          </button>
          <form onSubmit={(event) => { event.preventDefault(); action(`/pools/${pool.id}/reject/`, 'Pool rejected.', { reason }) }}>
            <Field label="Reason for rejecting this pool" value={reason} onChange={setReason} required />
            <Submit busy={busy || !acceptanceOpen} secondary>Reject pool</Submit>
          </form>
        </div>}
        {['OPEN', 'ACCEPTED', 'DRIVER_ARRIVED'].includes(pool.status) && <form className="sub-form" onSubmit={(event) => { event.preventDefault(); action(`/pools/${pool.id}/unassign/`, 'Pool unassignment requested.', { reason }) }}>
          <Field label="Reason for unassigning this pool" value={reason} onChange={setReason} required />
          <Submit busy={busy} secondary>Unassign pool</Submit>
        </form>}
      </Card>
      <DriverLifecycle pool={pool} members={members} run={run} busy={busy} refreshKey={refreshKey} onRefresh={refreshSelectedPool} />
    </div>}
  </Page>
}

function DriverLifecycle({ pool, members, run, busy, refreshKey, onRefresh }) {
  const [rideId, setRideId] = useState('')
  const [ride, setRide] = useState(null)
  const [rideError, setRideError] = useState('')
  const [fare, setFare] = useState(null)
  const [emergencyCategory, setEmergencyCategory] = useState('VEHICLE_BREAKDOWN')
  const [emergencyDescription, setEmergencyDescription] = useState('')
  const [emergencyReportId, setEmergencyReportId] = useState('')

  useEffect(() => {
    if (!members?.length) return
    setRideId((current) => current && members.some((member) => String(member.ride_id) === String(current))
      ? current : String(members[0].ride_id))
  }, [members])

  useEffect(() => {
    if (!rideId) { setRide(null); setRideError(''); return undefined }
    let active = true
    api(`/rides/${rideId}/`).then((data) => {
      if (active) { setRide(data); setRideError('') }
    }).catch((error) => {
      if (active) { setRide(null); setRideError(error.message) }
    })
    return () => { active = false }
  }, [rideId, pool.id, refreshKey])

  const lifecycle = async (action, text) => {
    if (!rideId) return
    const result = await run(() => api(`/rides/${rideId}/${action}/`, { method: 'POST', body: {} }), text)
    if (result) {
      try { setRide(await api(`/rides/${rideId}/`)) } catch (error) { setRideError(error.message) }
      await onRefresh()
    }
  }
  const fetchFare = async () => {
    const result = await run(() => api(`/rides/${rideId}/fare/`))
    if (result) setFare(result)
  }
  const reportEmergency = (event) => {
    event.preventDefault()
    if (!window.confirm('Report an emergency for this started trip? The service will interrupt the active pool and notify its passengers.')) return
    run(() => api('/emergencies/', { method: 'POST', body: { ride_id: rideId, category: emergencyCategory, description: emergencyDescription } }), 'Emergency report submitted.').then(async (result) => {
      if (result) { setEmergencyReportId(result.id); setEmergencyDescription(''); try { setRide(await api(`/rides/${rideId}/`)) } catch (error) { setRideError(error.message) }; await onRefresh() }
    })
  }
  const rideStatus = ride?.status
  const canArrive = pool.status === 'ACCEPTED' && rideStatus === 'ACCEPTED'
  const canStart = pool.status === 'DRIVER_ARRIVED' && rideStatus === 'DRIVER_ARRIVED'
  const canComplete = pool.status === 'STARTED' && rideStatus === 'STARTED'
  const canMarkPaid = rideStatus === 'COMPLETED' && ride?.fare?.payment_status !== 'PAID'
  const canReportEmergency = pool.status === 'STARTED' && rideStatus === 'STARTED'

  return <Card title="Trip lifecycle">
    <p>Actions become available when the selected ride reaches the corresponding server-confirmed status.</p>
    {members?.length
      ? <Select label="Ride" value={rideId || String(members[0].ride_id)} onChange={setRideId} options={members.map((member) => String(member.ride_id))} />
      : <Field label="Ride ID" value={rideId} onChange={setRideId} required />}
    {rideError && <p className="inline-error" role="alert">{rideError}</p>}
    {ride && <p className="muted">Selected ride status: {label(ride.status)}</p>}
    <div className="button-grid">
      <button type="button" className="secondary" disabled={busy || !canArrive} onClick={() => { if (window.confirm('Confirm arrival at pickup?')) lifecycle('arrive', 'Arrival recorded.') }}>Mark arrived</button>
      <button type="button" className="secondary" disabled={busy || !canStart} onClick={() => { if (window.confirm('Start this trip?')) lifecycle('start', 'Trip started.') }}>Start trip</button>
      <button type="button" className="primary" disabled={busy || !canComplete} onClick={() => { if (window.confirm('Complete this ride?')) lifecycle('complete', 'Trip completion recorded.') }}>Complete trip</button>
      <button type="button" className="secondary" disabled={busy || !canMarkPaid} onClick={() => lifecycle('mark-paid', 'Payment status update recorded.')}>Mark paid</button>
    </div>
    {canReportEmergency && <form className="emergency-action" onSubmit={reportEmergency}>
      <h4>Emergency assistance</h4>
      <Select label="Emergency category" value={emergencyCategory} onChange={setEmergencyCategory} options={['VEHICLE_BREAKDOWN', 'ACCIDENT', 'DRIVER_HEALTH_ISSUE', 'ROAD_BLOCK', 'OTHER_EMERGENCY']} />
      <TextArea label="Description (optional)" value={emergencyDescription} onChange={setEmergencyDescription} />
      <button className="danger" disabled={busy}>Report an emergency</button>
    </form>}
    {rideStatus === 'INTERRUPTED' && emergencyReportId && <div className="emergency-action"><p>Emergency report #{emergencyReportId} is open. Continue its ride-specific resolution.</p><button type="button" className="secondary" onClick={() => { window.dispatchEvent(new CustomEvent('driver-emergency-context', { detail: { rideId, reportId: emergencyReportId } })); window.dispatchEvent(new CustomEvent('navigate', { detail: 'safety' })) }}>Open emergency resolution</button></div>}
    <div className="action-row">
      <button type="button" className="secondary" disabled={busy || !rideId} onClick={fetchFare}>View fare</button>
      {fare && <span>{money(fare.final_poisha)}</span>}
    </div>
  </Card>
}

function PoolRow({ pool, open }) { const deadline = pool.status === 'OPEN' && pool.created_at ? `Respond by ${date(new Date(new Date(pool.created_at).getTime() + 5 * 60_000).toISOString())}` : date(pool.created_at); return <button type="button" className="list-row" onClick={open}><span><strong>Pool #{pool.id}</strong><small>{deadline}</small></span><Status value={pool.status} /></button> }

function DriverEarnings({ run, refreshKey }) {
  const state = useLoad(() => api('/driver/income-summary/'), [refreshKey])
  const history = useLoad(() => apiAll('/rides/'), [refreshKey])
  const pastPools = useLoad(() => apiAll('/pools/history/'), [refreshKey])
  const [ride, setRide] = useState(null)
  const [pool, setPool] = useState(null)
  const [members, setMembers] = useState(null)
  const [poolError, setPoolError] = useState('')
  const openPool = async (row) => {
    try {
      const [detail, rows] = await Promise.all([api(`/pools/${row.id}/`), apiAll(`/pools/${row.id}/members/`)] )
      setPool(detail)
      setMembers(rows)
      setPoolError('')
    } catch (error) { setPoolError(error.message) }
  }
  return <Page title="Earnings & history" intro="Income totals and trip history are returned by the service."><Card title="Income summary">{state.error ? <Loading error={state.error} /> : state.loading ? <Loading /> : <InfoRows data={{ collected_poisha: Object.entries(state.data?.collected_poisha || {}).map(([k,v]) => `${k}: ${money(v)}`).join(' · '), pending_poisha: Object.entries(state.data?.pending_poisha || {}).map(([k,v]) => `${k}: ${money(v)}`).join(' · ') }} />}</Card><Card title="Trip history"><DataList data={history.data} loading={history.loading} empty={history.error || 'No trips are visible in your history.'}>{(item) => <RideRow ride={item} onOpen={() => run(() => api(`/rides/${item.id}/`)).then(setRide)} />}</DataList>{ride && <InfoRows data={ride} />}</Card><Card title="Past Pools"><DataList data={pastPools.data} loading={pastPools.loading} empty={pastPools.error || 'No past pools are available.'}>{(item) => <PoolRow pool={item} open={() => openPool(item)} />}</DataList>{poolError && <p className="inline-error" role="alert">{poolError}</p>}{pool && <><InfoRows data={pool} /><DataList data={members} empty="No trip details are available for this pool.">{(member) => <div className="membership-card"><strong>Ride #{member.ride_id} · {member.passenger_name}</strong><small>{label(member.ride_status)} · {member.seats} seat(s) · {money(member.fare?.final_poisha)} · {label(member.fare?.payment_status)}</small></div>}</DataList></>}</Card></Page>
}

function DriverSafety({ run, busy, refreshKey, emergencyContext }) {
  const notices = useLoad(() => apiAll('/driver/complaint-notices/'), [refreshKey])
  const rides = useLoad(() => apiAll('/rides/'), [refreshKey])
  const emergencyReports = useLoad(() => apiAll('/driver/emergency-reports/'), [refreshKey])
  const [rideId, setRideId] = useState('')
  const [category, setCategory] = useState('VEHICLE_BREAKDOWN')
  const [description, setDescription] = useState('')
  const [reportId, setReportId] = useState('')
  const [proposal, setProposal] = useState(null)
  const [pendingProposals, setPendingProposals] = useState([])
  const [resumeId, setResumeId] = useState('')
  const startedRideIds = unwrapList(rides.data).filter((ride) => ride.status === 'STARTED').map((ride) => String(ride.id))
  const interruptedRideIds = unwrapList(rides.data).filter((ride) => ride.status === 'INTERRUPTED').map((ride) => String(ride.id))
  const interruptedRideKey = interruptedRideIds.join(',')
  useEffect(() => {
    let active = true
    if (!interruptedRideKey) return () => { active = false }
    Promise.all(interruptedRideKey.split(',').map((id) => api(`/rides/${id}/`).catch(() => null))).then((details) => {
      if (active) setPendingProposals(details.filter((detail) => detail?.completion_proposal_status === 'PENDING' && detail.pending_completion_proposal_id))
    })
    return () => { active = false }
  }, [interruptedRideKey, refreshKey])
  const visiblePendingProposals = interruptedRideKey ? pendingProposals : []
  useEffect(() => {
    if (!emergencyContext) return
    setRideId(String(emergencyContext.rideId || ''))
    setReportId(String(emergencyContext.reportId || ''))
    setResumeId(String(emergencyContext.reportId || ''))
  }, [emergencyContext])
  return <Page title="Safety & notices" intro="Emergency actions apply to a started trip and are checked against your active membership."><Card title="Your emergency reports"><DataList data={emergencyReports.data} loading={emergencyReports.loading} empty={emergencyReports.error || 'No emergency reports are available.'}>{(row) => <button type="button" className="list-row" onClick={() => { setReportId(row.id); setResumeId(row.id); if (!rideId && interruptedRideIds.length === 1) setRideId(interruptedRideIds[0]) }}><span><strong>Report #{row.id} · {label(row.category)}</strong><small>{date(row.created_at)}</small></span><Status value={row.status} /></button>}</DataList></Card>{visiblePendingProposals.length > 0 && <Card title="Pending completion proposals"><DataList data={visiblePendingProposals}>{(item) => <div className="list-row static"><span><strong>Ride #{item.id}</strong><small>Awaiting Passenger confirmation</small></span><button className="text-button" disabled={busy} onClick={() => run(() => api(`/emergency-completion-proposals/${item.pending_completion_proposal_id}/withdraw/`, { method: 'POST' }), 'Completion proposal withdrawn.')}>Withdraw proposal</button></div>}</DataList></Card>}<div className="split-grid"><Card title="Report an emergency"><form onSubmit={(e) => { e.preventDefault(); run(() => api('/emergencies/', { method: 'POST', body: { ride_id: rideId, category, description } }), 'Emergency report submitted.').then((data) => { if (data) { setReportId(data.id); setResumeId(data.id) } }) }}><Select label="Started ride" value={rideId} onChange={setRideId} options={startedRideIds} /><Select label="Category" value={category} onChange={setCategory} options={['VEHICLE_BREAKDOWN', 'ACCIDENT', 'DRIVER_HEALTH_ISSUE', 'ROAD_BLOCK', 'OTHER_EMERGENCY']} /><TextArea label="Description (optional)" value={description} onChange={setDescription} /><Submit busy={busy || rides.loading || !startedRideIds.length}>Submit emergency report</Submit></form></Card><Card title="Emergency completion proposal"><form onSubmit={(e) => { e.preventDefault(); run(() => api(`/emergencies/${reportId}/completion-proposals/`, { method: 'POST', body: { ride_id: rideId } }), 'Completion proposal submitted.').then(setProposal) }}><Field label="Emergency report ID" value={reportId} onChange={setReportId} required /><Select label="Interrupted ride" value={rideId} onChange={setRideId} options={interruptedRideIds} /><Submit busy={busy || !reportId || !interruptedRideIds.length}>Propose trip completion</Submit></form>{proposal && <p>Proposal status: <Status value={proposal.status || 'PENDING'} /></p>}{proposal?.status === 'PENDING' && <form className="sub-form" onSubmit={(e) => { e.preventDefault(); run(() => api(`/emergency-completion-proposals/${proposal.id}/withdraw/`, { method: 'POST' }), 'Completion proposal withdrawn.').then((result) => result && setProposal(result)) }}><Submit busy={busy} secondary>Withdraw proposal</Submit></form>}<form className="sub-form" onSubmit={(e) => { e.preventDefault(); run(() => api(`/emergencies/${resumeId}/resolve/`, { method: 'POST', body: { ride_id: rideId } }), 'Emergency ride response sent.') }}><Field label="Emergency report ID to resume" value={resumeId} onChange={setResumeId} required /><Select label="Interrupted ride" value={rideId} onChange={setRideId} options={interruptedRideIds} /><Submit busy={busy || !resumeId || !interruptedRideIds.length}>Resume trip</Submit></form></Card></div><Card title="Driver complaint notices"><DataList data={notices.data} loading={notices.loading} empty={notices.error || 'No resolved warning notices.'}>{(row) => <div className="list-row static"><span><strong>{label(row.category)}</strong><small>{row.admin_message || 'A warning was issued.'}</small></span><Status value={row.decision || 'WARNING'} /></div>}</DataList></Card></Page>
}

function Notifications({ run, refreshKey, role }) {
  const state = useLoad(() => apiAll('/notifications/'), [refreshKey])
  return <Page title="Notifications" intro="Notifications are visible only to their recipient."><Card title="Recent updates"><DataList data={state.data} loading={state.loading} empty={state.error || 'No notifications yet.'}>{(row) => <div className="list-row static"><span><strong>{label(row.type)}</strong><small>{date(row.created_at)}{row.ride_request_id ? ` · Ride ${row.ride_request_id}` : ''}{row.pool_id ? ` · Pool ${row.pool_id}` : ''}</small>{row.type === 'TRIP_INTERRUPTED' && <small>Emergency category: {row.emergency_categories?.length ? row.emergency_categories.map(label).join(', ') : 'Not available'}.</small>}{row.type === 'TRIP_INTERRUPTED' && role === 'PASSENGER' && <small>If anyone is in immediate danger, contact your local emergency services.</small>}</span><div className="action-row">{role === 'PASSENGER' && row.ride_request_id && <button className="text-button" onClick={() => window.dispatchEvent(new CustomEvent('open-passenger-ride', { detail: row.ride_request_id }))}>View ride</button>}{row.read_at ? <span className="muted">Read</span> : <button className="text-button" onClick={() => run(() => api(`/notifications/${row.id}/read/`, { method: 'POST', body: {} }), 'Notification marked as read.')}>Mark read</button>}</div></div>}</DataList></Card></Page>
}

function Settings({ user, run, busy }) {
  const [name, setName] = useState(user.full_name || '')
  const [password, setPassword] = useState('')
  const [phone, setPhone] = useState('')
  const [gender, setGender] = useState('')
  const [operation, setOperation] = useState('')
  const [otpCode, setOtpCode] = useState('')
  const [challengeId, setChallengeId] = useState('')
  const [otpPurpose, setOtpPurpose] = useState('')
  const [otpDeliveryMode, setOtpDeliveryMode] = useState(null)
  const [lifecycle, setLifecycle] = useState(null)
  const canEditAccount = user.account_status === 'ACTIVE' && !user.is_suspended
  const requestOtp = async (purpose, targetPhone = user.phone_number) => {
    const data = await run(() => api('/auth/otp/request/', { method: 'POST', body: { phone_number: targetPhone, purpose } }), 'Verification request created. Enter the code when it arrives.')
    if (data) { setOperation(data.operation_handle); setOtpPurpose(purpose); setOtpDeliveryMode(data.delivery_mode); setChallengeId('') }
  }
  const verifyOtp = async (event) => {
    event.preventDefault()
    const result = await run(() => api('/auth/otp/verify/', { method: 'POST', body: { operation_handle: operation, code: otpCode } }), 'Code verified for this account change.')
    if (result?.challenge_id) setChallengeId(result.challenge_id)
  }
  return <Page title="Settings" intro="Manage account details and lifecycle. Security-sensitive changes use verified OTP and server authorization."><div className="split-grid">{canEditAccount && <Card title="Profile"><form onSubmit={(e) => { e.preventDefault(); run(() => api('/profile/', { method: 'PATCH', body: { full_name: name } }), 'Profile updated.') }}><Field label="Full name" value={name} onChange={setName} required /><p className="muted">Phone: {user.phone_number || 'Not returned'}</p><Submit busy={busy}>Save profile</Submit></form></Card>}
    {canEditAccount && <Card title="Change phone number"><form onSubmit={async (e) => { e.preventDefault(); const newPhone = normalizeBangladeshPhone(phone); const check = await run(() => api('/profile/phone-change/', { method: 'POST', body: { new_phone_number: newPhone, current_password: password } }), 'Phone number is eligible for verification.'); if (check?.eligible_for_phone_change) await requestOtp('PHONE_CHANGE', newPhone) }}><Field label="New phone number" type="tel" inputMode="tel" placeholder="+8801XXXXXXXXX or 01XXXXXXXXX" value={phone} onChange={setPhone} required /><Field label="Current password" type="password" value={password} onChange={setPassword} required /><Submit busy={busy}>Check and request verification</Submit></form>{otpPurpose === 'PHONE_CHANGE' && otpDeliveryMode === 'SIMULATED' && <p className="inline-note" role="status">Simulated OTP: this development/demo code is printed by the backend and is not an SMS.</p>}<form className="sub-form" onSubmit={verifyOtp}><Field label="OTP verification code" value={otpCode} onChange={setOtpCode} required /><Submit busy={busy} secondary>Verify code</Submit></form>{challengeId && otpPurpose === 'PHONE_CHANGE' && <button className="secondary sub-form" onClick={() => run(() => api('/profile/phone-change/confirm/', { method: 'POST', body: { challenge_id: challengeId } }), 'Phone number updated.')}>Confirm verified phone change</button>}</Card>}
    {canEditAccount && user.role === 'PASSENGER' && <Card title="Change gender"><form onSubmit={(e) => { e.preventDefault(); requestOtp('GENDER_CHANGE') }}><Select label="New gender" value={gender} onChange={setGender} options={['', 'FEMALE', 'MALE']} /><button type="submit" className="secondary" disabled={busy || !gender}>Request verification code</button></form>{otpPurpose === 'GENDER_CHANGE' && otpDeliveryMode === 'SIMULATED' && <p className="inline-note" role="status">Simulated OTP: this development/demo code is printed by the backend and is not an SMS.</p>}<form className="sub-form" onSubmit={verifyOtp}><Field label="OTP verification code" value={otpCode} onChange={setOtpCode} required /><Submit busy={busy} secondary>Verify code</Submit></form>{challengeId && otpPurpose === 'GENDER_CHANGE' && <form className="sub-form" onSubmit={(e) => { e.preventDefault(); run(() => api('/profile/gender-change/', { method: 'POST', body: { new_gender: gender, current_password: password, challenge_id: challengeId } }), 'Gender change submitted.') }}><Field label="Current password" type="password" value={password} onChange={setPassword} required /><Submit busy={busy}>Save gender</Submit></form>}</Card>}
    <Card title="Account deletion and restoration"><button className="secondary" onClick={() => run(() => api('/account/lifecycle/')).then(setLifecycle)}>Check account lifecycle</button>{lifecycle && <pre className="safe-json">{JSON.stringify(lifecycle, null, 2)}</pre>}<p>Deletion begins the account recovery workflow. Restoration requires the signed-in account, password confirmation and a verified restoration challenge.</p>{canEditAccount && <button className="danger" disabled={busy} onClick={() => { if (window.confirm('Request account deletion? Your REQUESTED, MATCHED, ACCEPTED and DRIVER_ARRIVED rides will be canceled. STARTED and INTERRUPTED rides will continue. Canceled rides will not be restored if you restore this account.')) run(() => api('/account/deletion-request/', { method: 'POST' }), 'Account deletion request submitted.') }}>Request account deletion</button>}{user.account_status === 'DELETION_PENDING' && <><button className="secondary" onClick={() => requestOtp('ACCOUNT_RESTORE')}>Request account restoration code</button>{otpPurpose === 'ACCOUNT_RESTORE' && otpDeliveryMode === 'SIMULATED' && <p className="inline-note" role="status">Simulated OTP: this development/demo code is printed by the backend and is not an SMS.</p>}{otpPurpose === 'ACCOUNT_RESTORE' && <form className="sub-form" onSubmit={verifyOtp}><Field label="OTP verification code" value={otpCode} onChange={setOtpCode} required /><Submit busy={busy} secondary>Verify code</Submit></form>}{challengeId && otpPurpose === 'ACCOUNT_RESTORE' && <form className="sub-form" onSubmit={(e) => { e.preventDefault(); run(() => api('/account/restore/', { method: 'POST', body: { password, confirmed: true, challenge_id: challengeId } }), 'Account restoration processed.') }}><Field label="Current password" type="password" value={password} onChange={setPassword} required /><label className="check-field"><input type="checkbox" required /> I confirm I want to restore this account.</label><Submit busy={busy}>Restore account</Submit></form>}</>}</Card></div></Page>
}

function AdminWorkspace({ screen, run, busy, refreshKey }) {
  if (screen === 'people') return <AdminPeople run={run} busy={busy} refreshKey={refreshKey} />
  if (screen === 'operations') return <AdminOperations run={run} busy={busy} refreshKey={refreshKey} />
  if (screen === 'emergencies') return <AdminEmergencies run={run} busy={busy} refreshKey={refreshKey} />
  if (screen === 'complaints') return <AdminComplaints run={run} busy={busy} refreshKey={refreshKey} />
  if (screen === 'service-area') return <AdminServiceArea run={run} busy={busy} refreshKey={refreshKey} />
  if (screen === 'audit') return <AdminAudit run={run} refreshKey={refreshKey} />
  if (screen === 'security-events') return <AdminSecurityEvents refreshKey={refreshKey} />
  if (screen === 'sensitive') return <AdminSensitive run={run} busy={busy} />
  return <AdminOverview refreshKey={refreshKey} />
}

function AdminOverview({ refreshKey }) {
  const summary = useLoad(async () => {
    const endpoints = { drivers: '/admin/drivers/', rides: '/admin/rides/', pools: '/admin/pools/', emergencies: '/admin/emergencies/', complaints: '/admin/complaints/' }
    const results = await Promise.all(Object.entries(endpoints).map(async ([key, path]) => {
      try { return [key, { rows: unwrapList(await apiAll(path)), error: '' }] }
      catch (error) { return [key, { rows: [], error: error.message }] }
    }))
    return Object.fromEntries(results)
  }, [refreshKey])
  const value = (key) => summary.loading ? 'Loading' : summary.data?.[key]?.error ? 'Unavailable' : summary.data?.[key]?.rows.length ?? 'Unavailable'
  const detail = (key) => summary.data?.[key]?.error || 'Current records returned by the service'
  return <Page title="Admin overview" intro="Operational counts come from the Admin service endpoints; open each queue for record details."><div className="summary-grid"><Metric title="Drivers" value={value('drivers')} detail={detail('drivers')} /><Metric title="Rides monitored" value={value('rides')} detail={detail('rides')} /><Metric title="Pools monitored" value={value('pools')} detail={detail('pools')} /><Metric title="Emergency reports" value={value('emergencies')} detail={detail('emergencies')} /><Metric title="Complaints" value={value('complaints')} detail={detail('complaints')} /></div><div className="split-grid"><Card title="Operations"><p>Review ride and pool status, participant details and service actions.</p><a href="#operations" className="primary link-button" onClick={(e) => { e.preventDefault(); window.dispatchEvent(new CustomEvent('navigate', { detail: 'operations' })) }}>Open operations</a></Card><Card title="Emergency queue"><p>Review the service's open and resolved emergency reports.</p><a href="#emergencies" className="secondary link-button" onClick={(e) => { e.preventDefault(); window.dispatchEvent(new CustomEvent('navigate', { detail: 'emergencies' })) }}>Open queue</a></Card></div></Page>
}
function AdminServiceArea({ run, busy, refreshKey }) {
  const area = useLoad(() => api('/admin/service-area/'), [refreshKey])
  const [geometry, setGeometry] = useState('')
  const [reason, setReason] = useState('')
  const save = async (event) => {
    event.preventDefault()
    let parsed
    try { parsed = JSON.parse(geometry) } catch { window.alert('Enter valid GeoJSON for a Polygon or MultiPolygon.'); return }
    const saved = await run(() => api('/admin/service-area/', { method: 'PUT', body: { geometry: parsed, reason } }), 'Service area saved and audited.')
    if (!saved) return
    setGeometry('')
    setReason('')
  }
  return <Page title="Phase 2 service area" intro="The Phase 2 service boundary is Admin-managed GeoJSON. Coordinates use longitude, latitude order. A verified Dhaka boundary must be supplied before accepting Phase 2 rides.">
    <Card title="Current boundary">{area.loading ? <Loading /> : area.error ? <Loading error={area.error} /> : area.data?.configured ? <><InfoRows data={{ version: area.data.version, updated_at: area.data.updated_at }} /><pre className="safe-json">{JSON.stringify(area.data.geometry, null, 2)}</pre></> : <p>No service area is configured. Passenger ride creation remains unavailable until a valid boundary is saved.</p>}</Card>
    <Card title="Replace service boundary"><form onSubmit={save}><TextArea label="GeoJSON Polygon or MultiPolygon geometry" value={geometry} onChange={setGeometry} required /><Field label="Audit reason" value={reason} onChange={setReason} required /><p className="fine-print">The backend checks geometry type, coordinate ranges and polygon validity. The saved change is recorded in the Admin audit log.</p><Submit busy={busy}>Save service area</Submit></form></Card>
  </Page>
}

function AdminPeople({ run, busy, refreshKey }) {
  const drivers = useLoad(() => apiAll('/admin/drivers/'), [refreshKey])
  const deferredPurges = useLoad(() => apiAll('/admin/deferred-purges/'), [refreshKey])
  const [context, setContext] = useState({ type: 'ride_id', id: '' })
  const [rows, setRows] = useState(null)
  const [lookupLoading, setLookupLoading] = useState(false)
  const [userFilters, setUserFilters] = useState({ q: '', role: '', account_status: '', is_suspended: '' })
  const [userRows, setUserRows] = useState(null)
  const [userSearchLoading, setUserSearchLoading] = useState(false)
  const [userId, setUserId] = useState('')
  const [reason, setReason] = useState('')
  const [result, setResult] = useState(null)
  const lookUp = async (event) => {
    event.preventDefault()
    setLookupLoading(true)
    const data = await run(() => api(`/admin/users/?${context.type}=${encodeURIComponent(context.id)}`))
    if (data) setRows(data)
    setLookupLoading(false)
  }
  const searchUsers = async (event) => {
    event.preventDefault()
    setUserSearchLoading(true)
    const params = new URLSearchParams()
    Object.entries(userFilters).forEach(([key, value]) => { if (value) params.set(key, value) })
    const query = params.toString()
    const data = await run(() => apiAll(`/admin/users/${query ? `?${query}` : ''}`))
    if (data) setUserRows(data)
    setUserSearchLoading(false)
  }
  return <Page title="People & vehicles" intro="Admin account and vehicle views omit phone, gender and exact locations.">
    <div className="split-grid">
      <Card title="Search and filter users"><form onSubmit={searchUsers}><Field label="Name or user ID" value={userFilters.q} onChange={(value) => setUserFilters({ ...userFilters, q: value })} /><Select label="Role" value={userFilters.role} onChange={(value) => setUserFilters({ ...userFilters, role: value })} options={['', 'PASSENGER', 'DRIVER']} /><Select label="Account status" value={userFilters.account_status} onChange={(value) => setUserFilters({ ...userFilters, account_status: value })} options={['', 'ACTIVE', 'DELETION_PENDING']} /><Select label="Suspended" value={userFilters.is_suspended} onChange={(value) => setUserFilters({ ...userFilters, is_suspended: value })} options={['', 'true', 'false']} /><div className="action-row"><Submit busy={userSearchLoading}>Search users</Submit><button type="button" className="secondary" onClick={() => { const cleared = { q: '', role: '', account_status: '', is_suspended: '' }; setUserFilters(cleared); setUserRows(null) }}>Clear filters</button></div></form><DataList data={userRows} loading={userSearchLoading} empty={userRows ? 'No users match these filters.' : 'Enter filters and search to find users.'}>{(row) => <button className="list-row" onClick={() => setUserId(row.id)}><span><strong>{row.full_name} · #{row.id}</strong><small>{label(row.role)} · {label(row.account_status)}</small></span><Status value={row.is_suspended ? 'SUSPENDED' : 'ACTIVE'} /></button>}</DataList></Card>
      <Card title="Drivers"><DataList data={drivers.data} loading={drivers.loading} empty={drivers.error || 'No Drivers are available.'}>{(row) => <button className="list-row" onClick={() => setUserId(row.id)}><span><strong>{row.full_name} · #{row.id}</strong><small>{label(row.account_status)} · {label(row.availability)} · {row.vehicle_type ? label(row.vehicle_type) : 'No vehicle'}</small></span><Status value={row.is_suspended ? 'SUSPENDED' : row.vehicle_status || 'ACTIVE'} /></button>}</DataList></Card>
      <Card title="Find trip participants"><form onSubmit={lookUp}><Select label="Context" value={context.type} onChange={(value) => setContext({ ...context, type: value })} options={['ride_id', 'pool_id']} /><Field label="Ride or pool ID" value={context.id} onChange={(value) => setContext({ ...context, id: value })} required /><Submit busy={busy}>Find participants</Submit></form><DataList data={rows} loading={lookupLoading} empty={rows ? 'No participants found.' : 'Search by a ride or pool ID.'}>{(row) => <button className="list-row" onClick={() => setUserId(row.id)}><span><strong>{row.full_name} · #{row.id}</strong><small>{label(row.role)} · {label(row.account_status)}</small></span><Status value={row.is_suspended ? 'SUSPENDED' : 'ACTIVE'} /></button>}</DataList></Card>
      <Card title="Suspend or reactivate user"><form onSubmit={(event) => { event.preventDefault(); if (!window.confirm('Suspend this user?')) return; run(() => api(`/admin/users/${userId}/suspend/`, { method: 'POST', body: { reason } }), 'User suspension processed.').then(setResult) }}><Field label="User ID" value={userId} onChange={setUserId} required /><Field label="Reason" value={reason} onChange={setReason} required /><Submit busy={busy}>Suspend user</Submit></form><form className="sub-form" onSubmit={(event) => { event.preventDefault(); run(() => api(`/admin/users/${userId}/reactivate/`, { method: 'POST', body: { reason } }), 'User reactivation processed.').then(setResult) }}><Submit busy={busy} secondary>Reactivate user</Submit></form>{result && <pre className="safe-json">{JSON.stringify(result, null, 2)}</pre>}</Card>
    </div>
    <Card title="Deferred account purges"><p>Accounts past the original recovery deadline remain listed while an unresolved complaint or emergency holds the purge. Phone and gender are hidden.</p><DataList data={deferredPurges.data} loading={deferredPurges.loading} empty={deferredPurges.error || 'No accounts are currently deferred.'}>{(row) => <div className="list-row static"><span><strong>Account #{row.user_id} · {label(row.role)}</strong><small>Grace {date(row.grace_started_at)} · restore deadline {date(row.restore_deadline)} · holds: {row.holds.map((hold) => `${label(hold.type)} #${hold.id}`).join(', ')}</small></span><Status value="DEFERRED" /></div>}</DataList></Card>
    <AdminVehicleAction run={run} busy={busy} refreshKey={refreshKey} />
  </Page>
}

function AdminVehicleAction({ run, busy, refreshKey }) {
  const vehicles = useLoad(() => apiAll('/admin/vehicles/'), [refreshKey])
  const [id, setId] = useState('')
  const [reason, setReason] = useState('')
  return <Card title="Vehicle status actions"><DataList data={vehicles.data} loading={vehicles.loading} empty={vehicles.error || 'No vehicles are registered.'}>{(vehicle) => <button className="list-row" onClick={() => setId(vehicle.id)}><span><strong>{vehicle.model_name} · #{vehicle.id}</strong><small>{vehicle.driver_name} · {label(vehicle.vehicle_type)} · capacity {vehicle.capacity}</small></span><Status value={vehicle.status} /></button>}</DataList><div className="split-grid"><form onSubmit={(e) => { e.preventDefault(); if (!window.confirm('Suspend this vehicle?')) return; run(() => api(`/admin/vehicles/${id}/suspend/`, { method: 'POST', body: { reason } }), 'Vehicle suspension processed.') }}><Field label="Vehicle ID" value={id} onChange={setId} required /><Field label="Reason" value={reason} onChange={setReason} required /><Submit busy={busy}>Suspend vehicle</Submit></form><form onSubmit={(e) => { e.preventDefault(); if (!window.confirm('Reactivate this vehicle?')) return; run(() => api(`/admin/vehicles/${id}/reactivate/`, { method: 'POST', body: { reason } }), 'Vehicle reactivation processed.') }}><Field label="Vehicle ID" value={id} onChange={setId} required /><Field label="Reason" value={reason} onChange={setReason} required /><Submit busy={busy} secondary>Reactivate vehicle</Submit></form></div></Card>
}

function AdminOperations({ run, busy, refreshKey }) {
  const rides = useLoad(() => apiAll('/admin/rides/'), [refreshKey])
  const pools = useLoad(() => apiAll('/admin/pools/'), [refreshKey])
  const [rideId, setRideId] = useState('')
  const [poolId, setPoolId] = useState('')
  const [reason, setReason] = useState('')
  const [ride, setRide] = useState(null)
  const [pool, setPool] = useState(null)
  const [refreshError, setRefreshError] = useState('')

  const refreshRide = async (result) => {
    setRide((current) => current ? { ...current, status: result.status } : current)
    try {
      setRide(await api(`/admin/rides/${rideId}/`))
      setRefreshError('')
    } catch {
      setRefreshError('The ride action succeeded, but the updated details could not be loaded. Reload the ride details.')
    }
  }
  const refreshPool = async (result) => {
    setPool((current) => current ? { ...current, status: result.status } : current)
    try {
      const freshPool = await api(`/admin/pools/${poolId}/`)
      setPool(freshPool)
      if (ride && freshPool.memberships?.some((membership) => String(membership.ride_id) === String(rideId))) {
        setRide(await api(`/admin/rides/${rideId}/`))
      }
      setRefreshError('')
    } catch {
      setRefreshError('The pool action succeeded, but the updated details could not be loaded. Reload the affected details.')
    }
  }

  return <Page title="Rides & pools" intro="Admin ride and pool details deliberately omit phone, gender and exact GPS coordinates.">
    {refreshError && <p className="inline-note" role="status">{refreshError}</p>}
    <div className="split-grid"><Card title="All rides"><DataList data={rides.data} loading={rides.loading} empty={rides.error || 'No rides are available.'}>{(row) => <button className="list-row" onClick={() => { setRideId(row.id); run(() => api(`/admin/rides/${row.id}/`)).then(setRide) }}><span><strong>Ride #{row.id} · {label(row.status)}</strong><small>{row.passenger_name} · {row.seats} seat(s) · {date(row.requested_at)}</small></span>{row.completion_flag_code && <Status value={row.completion_flag_code} />}</button>}</DataList></Card><Card title="All pools"><DataList data={pools.data} loading={pools.loading} empty={pools.error || 'No pools are available.'}>{(row) => <button className="list-row" onClick={() => { setPoolId(row.id); run(() => api(`/admin/pools/${row.id}/`)).then(setPool) }}><span><strong>Pool #{row.id} · {label(row.status)}</strong><small>{row.driver_name || 'Driver'} · {label(row.vehicle_type)} · {row.seats_taken}/{row.capacity} seats · {date(row.created_at)}</small></span><Status value={row.status} /></button>}</DataList></Card></div>
    <div className="split-grid">
      <Card title="Ride detail and cancellation">
        <form onSubmit={(e) => { e.preventDefault(); run(() => api(`/admin/rides/${rideId}/`)).then(setRide) }}>
          <Field label="Ride ID" value={rideId} onChange={setRideId} required /><Submit busy={busy}>Load ride details</Submit>
        </form>
        {ride && <InfoRows data={ride} />}
        {ride && <form className="sub-form" onSubmit={(e) => {
          e.preventDefault()
          window.confirm('Cancel this ride with the supplied reason?') && run(() => api(`/admin/rides/${rideId}/cancel/`, { method: 'POST', body: { reason } }), 'Admin cancellation processed.')
            .then((result) => { if (result) refreshRide(result) })
        }}>
          <Field label="Cancellation reason" value={reason} onChange={setReason} required /><Submit busy={busy} secondary>Cancel ride</Submit>
        </form>}
      </Card>
      <Card title="Pool detail and force unassign">
        <form onSubmit={(e) => { e.preventDefault(); run(() => api(`/admin/pools/${poolId}/`)).then(setPool) }}>
          <Field label="Pool ID" value={poolId} onChange={setPoolId} required /><Submit busy={busy}>Load pool details</Submit>
        </form>
        {pool && <InfoRows data={pool} />}
        {pool && <form className="sub-form" onSubmit={(e) => {
          e.preventDefault()
          window.confirm('Force-unassign this pool with the supplied reason?') && run(() => api(`/admin/pools/${poolId}/force-unassign/`, { method: 'POST', body: { reason } }), 'Pool force-unassignment processed.')
            .then((result) => { if (result) refreshPool(result) })
        }}>
          <Field label="Reason" value={reason} onChange={setReason} required /><Submit busy={busy} secondary>Force unassign pool</Submit>
        </form>}
      </Card>
    </div>
  </Page>
}

function AdminEmergencies({ run, busy, refreshKey }) {
  const state = useLoad(() => apiAll('/admin/emergencies/'), [refreshKey])
  const [id, setId] = useState('')
  const [reason, setReason] = useState('')
  const [detail, setDetail] = useState(null)
  return <Page title="Emergency queue" intro="Review emergency reports and their affected rides. Resolve reports with an administrative reason; incidents are not assigned to individual Administrators.">
    <Card title="Reports"><DataList data={state.data} loading={state.loading} empty={state.error || 'No reports in the queue.'}>{(row) => <button className="list-row" onClick={() => { setId(row.id); run(() => api(`/emergencies/${row.id}/`)).then(setDetail) }}><span><strong>Report #{row.id} · {label(row.category)}</strong><small>{row.related_rides?.map((ride) => `Ride #${ride.ride_id} ${label(ride.status)}`).join(' · ') || 'No linked rides'} · {date(row.created_at)}{row.resolved_by ? ` · Resolved by ${row.resolved_by.full_name}` : ''}</small></span><Status value={row.status} /></button>}</DataList></Card>
    {detail && <Card title={`Report #${detail.id} details`}><InfoRows data={detail} /></Card>}
    <Card title="Resolve report"><form onSubmit={(event) => { event.preventDefault(); if (!window.confirm('Resolve this emergency report?')) return; run(() => api(`/admin/emergencies/${id}/resolve/`, { method: 'POST', body: { reason } }), 'Emergency report resolution processed.').then((result) => { if (result) run(() => api(`/emergencies/${id}/`)).then(setDetail) }) }}><Field label="Report ID" value={id} onChange={setId} required /><Field label="Resolution reason" value={reason} onChange={setReason} required /><Submit busy={busy}>Resolve emergency report</Submit></form></Card>
  </Page>
}

function AdminComplaints({ run, busy, refreshKey }) {
  const queue = useLoad(() => apiAll('/admin/complaints/'), [refreshKey])
  const [id, setId] = useState('')
  const [selected, setSelected] = useState(null)
  const [review, setReview] = useState(null)
  const [decision, setDecision] = useState('NO_ACTION')
  const [fields, setFields] = useState({ reason: '', decision_note: '', admin_message: '', note: '' })
  const patch = (key, value) => setFields((old) => ({ ...old, [key]: value }))

  return <Page title="Complaints" intro="Review complaint evidence, record an Admin decision, and add notes.">
    <Card title="Complaint queue">
      <DataList data={queue.data} loading={queue.loading} empty={queue.error || 'No complaints are available.'}>
        {(row) => <button className="list-row" onClick={() => { setId(row.id); setSelected(row) }}>
          <span><strong>Complaint #{row.id} · Ride #{row.ride_id}</strong><small>{label(row.category)} · {row.complainant_name || 'Passenger'} '+b+' {row.driver_name || 'Driver'} '+b+' {date(row.created_at)}</small></span><Status value={row.status} />
        </button>}
      </DataList>
    </Card>
    {selected && <Card title={'Complaint #' + selected.id + ' evidence'}>
      <InfoRows data={selected} exclude={['notes']} />
      {selected.notes?.map((note) => <p className="inline-note" key={note.id}>Admin note: {note.note}</p>)}
    </Card>}
    <Card title="Review a complaint">
      <form onSubmit={(event) => { event.preventDefault(); run(() => api('/admin/complaints/' + id + '/review/', { method: 'POST', body: {} }), 'Complaint review started.').then(setReview) }}>
        <Field label="Complaint ID" value={id} onChange={setId} required /><Submit busy={busy || !id}>Mark under review</Submit>
      </form>
      {review && <InfoRows data={review} />}
    </Card>
    <div className="split-grid">
      <Card title="Record a decision">
        <form onSubmit={(event) => {
          event.preventDefault()
          const body = { decision, reason: fields.reason, decision_note: fields.decision_note, ...(decision === 'WARNING' ? { admin_message: fields.admin_message } : {}) }
          if (decision === 'SUSPEND' && !window.confirm('Suspend the Driver as a result of this complaint decision?')) return
          run(() => api('/admin/complaints/' + id + '/decision/', { method: 'POST', body }), 'Complaint decision recorded.')
        }}>
          <Select label="Decision" value={decision} onChange={setDecision} options={['WARNING', 'SUSPEND', 'NO_ACTION']} />
          <Field label="Reason" value={fields.reason} onChange={(value) => patch('reason', value)} required />
          <TextArea label="Decision note" value={fields.decision_note} onChange={(value) => patch('decision_note', value)} required />
          {decision === 'WARNING' && <TextArea label="Message to Driver" value={fields.admin_message} onChange={(value) => patch('admin_message', value)} required />}
          <Submit busy={busy || !id}>Submit decision</Submit>
        </form>
      </Card>
      <Card title="Add an internal note">
        <form onSubmit={(event) => { event.preventDefault(); run(() => api('/admin/complaints/' + id + '/notes/', { method: 'POST', body: { note: fields.note } }), 'Internal note saved.') }}>
          <Field label="Note" value={fields.note} onChange={(value) => patch('note', value)} required /><Submit busy={busy || !id} secondary>Add note</Submit>
        </form>
      </Card>
    </div>
  </Page>
}

function AdminAudit({ refreshKey }) {
  const state = useLoad(() => apiAll('/admin/audit-logs/'), [refreshKey])
  return <Page title="Audit log" intro="Append-only administrative actions include their actor, target, reason and time."><Card title="Recent administrative actions"><DataList data={state.data} loading={state.loading} empty={state.error || 'No audit records are visible.'}>{(row) => <div className="list-row static"><span><strong>{label(row.action)} · {label(row.target_type)} #{row.target_id}</strong><small>Admin {row.actor_name || `#${row.actor_id}`} · {row.reason} · {date(row.created_at)}</small></span></div>}</DataList></Card></Page>
}

function AdminSecurityEvents({ refreshKey }) {
  const state = useLoad(() => apiAll('/admin/security-events/'), [refreshKey])
  return <Page title="Security events" intro="Security events are separate from the permanent administrative audit log and are retained for 90 days."><Card title="Unauthorized access attempts"><DataList data={state.data} loading={state.loading} empty={state.error || 'No security events are available.'}>{(row) => <div className="list-row static"><span><strong>{label(row.event_type)} · {row.method} {row.endpoint}</strong><small>{row.ip} · HTTP {row.status_code} · {row.attempt_count} attempt(s) · first {date(row.first_seen_at)} · last {date(row.last_seen_at)}{row.user_id ? ` · Account #${row.user_id}` : ''}</small><small>Unauthenticated {row.unauthenticated_count} · Admin denied {row.admin_denied_count} · Other {row.other_count}</small></span></div>}</DataList></Card></Page>
}

function AdminSensitive({ run, busy }) {
  const [form, setForm] = useState({ target_user_id: '', field: 'phone', reason: '', incident_type: 'complaint_id', incident_id: '' })
  const [result, setResult] = useState(null)
  const patch = (key, value) => setForm((old) => ({ ...old, [key]: value }))
  return <Page title="Restricted sensitive-data access" intro="Access requires Admin authorization, a non-empty reason, and exactly one complaint or emergency report context. Each attempt is audited. Incident location history is limited to rides linked to that incident and target account."><Card title="Request one protected field"><form onSubmit={(e) => { e.preventDefault(); run(() => api('/admin/sensitive-access/', { method: 'POST', body: { target_user_id: form.target_user_id, field: form.field, reason: form.reason, [form.incident_type]: form.incident_id } }), 'Sensitive access request completed.').then(setResult) }}><Field label="Target user ID" value={form.target_user_id} onChange={(v) => patch('target_user_id', v)} required /><Select label="Field" value={form.field} onChange={(v) => patch('field', v)} options={['phone', 'gender', 'location']} /><Field label="Incident reason" value={form.reason} onChange={(v) => patch('reason', v)} required /><Select label="Incident type" value={form.incident_type} onChange={(v) => patch('incident_type', v)} options={['complaint_id', 'emergency_report_id']} /><Field label="Incident ID" value={form.incident_id} onChange={(v) => patch('incident_id', v)} required /><Submit busy={busy}>Request authorized field</Submit></form>{result && <Card title="Authorized response"><InfoRows data={result} /></Card>}</Card></Page>
}

function InfoRows({ data, exclude = [] }) {
  if (!data || typeof data !== 'object') return null
  const rows = Object.entries(data).filter(([key, value]) => !exclude.includes(key) && value != null)
  return <dl className="info-rows">{rows.map(([key, value]) => <div key={key}><dt>{label(key)}</dt><dd>{typeof value === 'boolean' ? (value ? 'Yes' : 'No') : typeof value === 'object' ? JSON.stringify(formatApiValue(value, key)) : /fare|amount|income|poisha/i.test(key) && /^\d+$/.test(String(value)) ? money(value) : String(value)}</dd></div>)}</dl>
}

function formatApiValue(value, key = '') {
  if (Array.isArray(value)) return value.map((item) => formatApiValue(item, key))
  if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([childKey, child]) => [childKey, formatApiValue(child, childKey)]))
  if (typeof value === 'number' && /poisha/i.test(key)) return money(value)
  return value
}

export default App
