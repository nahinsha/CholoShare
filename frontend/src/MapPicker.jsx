import { useEffect, useRef } from 'react'
import L from 'leaflet'
import 'leaflet/dist/leaflet.css'

export default function MapPicker({ pickup, destination, driver, serviceArea, geometry, activeTarget, onPick }) {
  const element = useRef(null)
  const map = useRef(null)
  const markers = useRef({ pickup: null, destination: null, driver: null })
  const areaLayer = useRef(null)
  const routeLine = useRef(null)
  const activeTargetRef = useRef(activeTarget)
  const onPickRef = useRef(onPick)

  useEffect(() => { activeTargetRef.current = activeTarget; onPickRef.current = onPick }, [activeTarget, onPick])

  useEffect(() => {
    if (!element.current || map.current) return
    const instance = L.map(element.current, { scrollWheelZoom: false }).setView([23.78, 90.41], 12)
    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19,
      attribution: '&copy; OpenStreetMap contributors',
    }).addTo(instance)
    instance.on('click', (event) => {
      if (activeTargetRef.current) onPickRef.current(activeTargetRef.current, event.latlng.lat, event.latlng.lng)
    })
    map.current = instance
    const resize = window.setTimeout(() => instance.invalidateSize(), 120)
    return () => {
      window.clearTimeout(resize)
      instance.remove()
      map.current = null
      markers.current = { pickup: null, destination: null, driver: null }
      areaLayer.current = null
      routeLine.current = null
    }
  }, [])

  useEffect(() => {
    const instance = map.current
    if (!instance) return
    for (const [key, point] of [['pickup', pickup], ['destination', destination], ['driver', driver]]) {
      if (!point) {
        if (markers.current[key]) instance.removeLayer(markers.current[key])
        markers.current[key] = null
        continue
      }
      const icon = L.divIcon({ className: `cholo-map-marker ${key}`, html: '', iconSize: [26, 26], iconAnchor: [13, 13] })
      if (markers.current[key]) markers.current[key].setLatLng([point.latitude, point.longitude]).setIcon(icon)
      else markers.current[key] = L.marker([point.latitude, point.longitude], { icon }).addTo(instance)
    }
    if (areaLayer.current) instance.removeLayer(areaLayer.current)
    areaLayer.current = null
    if (serviceArea) areaLayer.current = L.geoJSON(serviceArea, { style: { color: '#535c49', weight: 2, fillOpacity: 0.08 } }).addTo(instance)
    if (geometry?.coordinates?.length) {
      const latlngs = geometry.coordinates.map(([longitude, latitude]) => [latitude, longitude])
      if (routeLine.current) routeLine.current.setLatLngs(latlngs)
      else routeLine.current = L.polyline(latlngs, { color: '#171717', weight: 4, opacity: 0.8 }).addTo(instance)
      instance.fitBounds(routeLine.current.getBounds(), { padding: [24, 24], maxZoom: 15 })
    } else {
      if (routeLine.current) instance.removeLayer(routeLine.current)
      routeLine.current = null
      const points = [pickup, destination, driver].filter(Boolean).map((point) => [point.latitude, point.longitude])
      if (points.length > 1) instance.fitBounds(points, { padding: [28, 28], maxZoom: 15 })
      else if (points.length === 1) instance.setView(points[0], Math.max(instance.getZoom(), 14))
    }
  }, [pickup, destination, driver, serviceArea, geometry])

  const placeMarkerAtCenter = (event) => {
    if (event.key !== 'Enter' || !activeTargetRef.current || !map.current) return
    event.preventDefault()
    const center = map.current.getCenter()
    onPickRef.current(activeTargetRef.current, center.lat, center.lng)
  }

  return <div className="map-wrap">
    <div ref={element} className="map-picker" role="application" tabIndex={0} aria-label="OpenStreetMap location picker. Use arrow keys to pan, then press Enter to place the selected marker at the map center." onKeyDown={placeMarkerAtCenter} />
    <p className="map-caption">{activeTarget ? `Tap the map or press Enter while focused on the map to place the ${activeTarget} marker.` : 'Choose pickup or destination, then tap the map to place its marker.'}</p>
  </div>
}
