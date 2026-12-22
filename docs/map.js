// Map page: zoning polygons, hover names, click popups, legend, and the zone list
import {
  FAMILIES,
  PERMISSIONS,
  escapeHtml,
  familyOf,
  getZoneData,
  loadJson,
  loadSiteData,
  sourceHtml,
  showError,
  zoneLabel,
  zoneTitle,
} from "./data.js";

// Leaflet, loaded by index.html as window.L
const Leaflet = window.L;

const NORMAL_OPACITY = 0.5;
const HOVER_OPACITY = 0.8;
const DOUBLE_TAP_MS = 300;
const DOUBLE_TAP_PIXELS = 30;
const TILES = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
const TILE_CREDIT =
  '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>';

/** PDs are dashed; color comes from the district family (a PD uses its base district once known) unless PDs are highlighted */
function polygonStyle(zoneId, zones, highlightPds) {
  const isPd = zones[zoneId]?.kind === "pd";
  const family = isPd && highlightPds ? "planned" : familyOf(zoneId, zones);
  return {
    fillColor: FAMILIES[family].color,
    fillOpacity: NORMAL_OPACITY,
    color: isPd ? "#333" : "#fff",
    weight: 1,
    dashArray: isPd ? "4 3" : null,
  };
}

/**
 * A table: Residential, Retail, Hotel, Office down the left; sizes that need a special use permit, Restaurant,
 * Day care, Industry down the right. Values come from the zone's stored `popup` in zones.json, not from its uses.
 */
function renderHeadlineUses(popup) {
  const pair = (label, code) => {
    const { mark, className } = PERMISSIONS[code || "none"];
    return `<td class="${className}">${label}</td><td class="${className}">${mark}</td>`;
  };
  // A PD that must follow its development plan shows its residential sizes as P* (check mark and asterisk)
  const residentialCode = popup.residentialCode || "P";
  const labelCode = popup.residential
    ? residentialCode
    : popup.residentialPermit
      ? "S"
      : "none";
  // Zones with no special-permit sizes show whether an accessory dwelling ("ADU") is allowed
  const cottage =
    popup.residential && !popup.residentialPermit
      ? pair("ADU", popup.adu)
      : "<td></td><td></td>";
  const sizeCell = (text, code) =>
    `<td class="${PERMISSIONS[code].className}">${PERMISSIONS[code].mark} ${text}</td>`;
  const rows = [
    `<td class="${PERMISSIONS[labelCode].className}">Residential</td>${popup.residential ? sizeCell(popup.residential, residentialCode) : `<td class="${PERMISSIONS.none.className}">${PERMISSIONS.none.mark}</td>`}${popup.residentialPermit ? pair(popup.residentialPermit, "S") : cottage}`,
    pair("Retail", popup.retail) + pair("Restaurant", popup.restaurant),
    pair("Hotel", popup.hotel) + pair("Day care", popup.daycare),
    pair("Office", popup.office) + pair("Industry", popup.industry),
  ];
  return `<table class="headline-uses">${rows.map((row) => `<tr>${row}</tr>`).join("")}</table>`;
}

async function renderPopup(zoneId) {
  const zoneData = await getZoneData(zoneId);
  const popup = zoneData.zone.popup;
  const parts = [`<b>${escapeHtml(zoneTitle(zoneData))}</b>`];
  if (popup) {
    parts.push(renderHeadlineUses(popup));
    if (popup.limits) parts.push(`<div>${escapeHtml(popup.limits)}</div>`);
    if (popup.mustFollowPlan)
      parts.push("<div>*Must follow development plan exactly</div>");
  } else {
    parts.push("<div>Rules set by ordinance</div>");
  }
  parts.push(
    `<div class="links"><a href="zone.html?id=${encodeURIComponent(zoneData.zoneId)}">Details →</a> ${sourceHtml(zoneData)}</div>`,
  );
  return parts.join("");
}

/** The legend, under a "Highlight PDs" checkbox whose state is in the URL as ?highlight=pds */
function addLegend(map, allZones, zones) {
  const url = new URL(location.href);
  const highlightPds = (highlighted) =>
    allZones.setStyle((feature) =>
      polygonStyle(feature.properties.zone, zones, highlighted),
    );

  const legend = Leaflet.control({ position: "bottomleft" });
  legend.onAdd = () => {
    const box = Leaflet.DomUtil.create("div");
    const families = Object.entries(FAMILIES)
      .map(
        ([key, family]) =>
          `<span><i class="${key}" style="background:${family.color}"></i>${family.label}</span>`,
      )
      .join("");
    box.innerHTML =
      `<label class="highlight-toggle"><input type="checkbox" />Highlight PDs</label>` +
      `<div class="legend">${families}</div>`;
    const checkbox = box.querySelector("input");
    checkbox.checked = url.searchParams.get("highlight") === "pds";
    if (checkbox.checked) highlightPds(true);
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) url.searchParams.set("highlight", "pds");
      else url.searchParams.delete("highlight");
      history.replaceState(null, "", url);
      highlightPds(checkbox.checked);
    });
    Leaflet.DomEvent.disableClickPropagation(box);
    return box;
  };
  legend.addTo(map);
}

function renderZoneList(data, polygonsByZone) {
  const listed = Object.entries(data.zones).filter(([zoneId]) =>
    polygonsByZone.has(zoneId),
  );
  const districts = listed.filter(([, zone]) => zone.kind === "district");
  const pds = listed.filter(([, zone]) => zone.kind === "pd");
  const listItem = ([zoneId]) =>
    `<li><a href="zone.html?id=${encodeURIComponent(zoneId)}">${escapeHtml(zoneLabel(zoneId, data))}</a></li>`;
  document.getElementById("zone-list").innerHTML =
    `<h3>Districts</h3><ul>${districts.map(listItem).join("")}</ul>` +
    `<h3>Planned developments</h3><ul>${pds.map(listItem).join("")}</ul>`;
}

// Leaflet's own double-tap fallback needs two clicks within 200ms, which most touch users miss
// Returns a function that says whether the latest tap was the second of a double tap
function enableDoubleTapZoom(map) {
  let firstTap = null;
  let isDoubleTap = false;

  map.getContainer().addEventListener("pointerdown", (event) => {
    if (!event.isPrimary || event.button !== 0) return; // Ignore 2nd finger pinch and right clicks
    if (event.target.closest(".leaflet-control")) return;
    const now = Date.now();
    const point = map.mouseEventToContainerPoint(event);
    isDoubleTap =
      firstTap !== null &&
      now - firstTap.time <= DOUBLE_TAP_MS &&
      point.distanceTo(firstTap.point) <= DOUBLE_TAP_PIXELS;
    if (isDoubleTap) {
      map.closePopup();
      map.setZoomAround(firstTap.latlng, map.getZoom() + 1);
      firstTap = null;
    } else if (event.target.closest(".leaflet-popup")) {
      firstTap = null;
    } else {
      const latlng = map.containerPointToLatLng(point);
      firstTap = { time: now, point, latlng };
    }
  });
  // The first tap's popup can move a link under the second tap
  map.getContainer().addEventListener(
    "click",
    (event) => {
      if (isDoubleTap && event.target.closest(".leaflet-popup"))
        event.preventDefault();
    },
    true,
  );
  return () => isDoubleTap;
}

async function initMap() {
  const data = await loadSiteData();
  const zoneShapes = await loadJson("data/zones.geojson");
  const map = Leaflet.map("map", {
    renderer: Leaflet.canvas({ padding: 0.5 }),
    doubleClickZoom: false,
  });
  const wasDoubleTap = enableDoubleTapZoom(map);
  Leaflet.tileLayer(TILES, {
    maxZoom: 19,
    attribution: TILE_CREDIT,
    keepBuffer: 4,
    updateInterval: 100,
  }).addTo(map);

  const polygonsByZone = new Map(); // zone id -> its polygons
  const setZoneOpacity = (zoneId, opacity) =>
    polygonsByZone
      .get(zoneId)
      .forEach((polygon) => polygon.setStyle({ fillOpacity: opacity }));

  const allZones = Leaflet.geoJSON(zoneShapes, {
    style: (feature) => polygonStyle(feature.properties.zone, data.zones),
    onEachFeature: (feature, polygon) => {
      const { zone: zoneId } = feature.properties;
      if (!polygonsByZone.has(zoneId)) polygonsByZone.set(zoneId, []);
      polygonsByZone.get(zoneId).push(polygon);
      polygon.bindTooltip(zoneLabel(zoneId, data), {
        sticky: true,
        direction: "top",
      });
      polygon.on("mouseover", () => setZoneOpacity(zoneId, HOVER_OPACITY));
      polygon.on("mouseout", () => setZoneOpacity(zoneId, NORMAL_OPACITY));
      polygon.on("click", async (event) => {
        const content = await renderPopup(zoneId);
        if (wasDoubleTap()) return;
        Leaflet.popup({ maxWidth: 300 })
          .setLatLng(event.latlng)
          .setContent(content)
          .openOn(map);
      });
    },
  }).addTo(map);
  map.fitBounds(allZones.getBounds());

  addLegend(map, allZones, data.zones);
  renderZoneList(data, polygonsByZone);
}

initMap().catch((error) => showError(document.getElementById("map"), error));
