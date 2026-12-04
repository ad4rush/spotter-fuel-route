"use strict";

const form = document.querySelector("#route-form");
const find = (id) => document.getElementById(id);
const status = find("status");
const formatMiles = new Intl.NumberFormat("en-US", { maximumFractionDigits: 1 });
const map = L.map("map", { preferCanvas: true, scrollWheelZoom: false }).setView([39.4, -96.9], 4);
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 19,
  attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>',
}).addTo(map);
let routeLayer;
let mapDownloadUrl;
let responseText;

function requestBody() {
  const location = (value) => {
    const match = value.match(/^\s*([+-]?\d+(?:\.\d+)?)\s*,\s*([+-]?\d+(?:\.\d+)?)\s*$/);
    return match ? { lat: Number(match[1]), lon: Number(match[2]) } : value.trim();
  };
  return { start: location(find("start").value), finish: location(find("finish").value) };
}

function showRequest() {
  find("request-json").textContent = JSON.stringify(requestBody(), null, 2);
}

function drawMap(geojson) {
  if (routeLayer) routeLayer.remove();
  const fuelMarkers = new Map();
  routeLayer = L.geoJSON(geojson, {
    style(feature) {
      if (feature.properties.kind === "estimated_access") {
        return { color: "#3f704a", weight: 3, dashArray: "5 5" };
      }
      return { color: "#174e3a", weight: 5, opacity: 0.95 };
    },
    pointToLayer(feature, position) {
      const props = feature.properties;
      const fuel = props.kind === "fuel";
      const marker = L.circleMarker(position, {
        color: "#193c30", fillColor: fuel ? "#dcf278" : "#fcfffa", fillOpacity: 1,
        weight: fuel ? 2 : 3, radius: fuel ? 10 : 6,
      });
      const label = document.createElement("span");
      label.textContent = fuel ? props.name : props.label;
      marker.bindPopup(label);
      if (fuel) {
        marker.bindTooltip(String(props.sequence), { permanent: true, direction: "center", className: "fuel-marker" });
        fuelMarkers.set(props.sequence, marker);
      }
      return marker;
    },
  }).addTo(map);
  map.fitBounds(routeLayer.getBounds(), { padding: [35, 35], maxZoom: 12 });
  return fuelMarkers;
}

function setResult(data) {
  const { fuel, trip, fuel_stops: stops } = data;
  const fuelMarkers = drawMap(data.map);
  find("total").textContent = '$' + fuel.estimated_total_fuel_cost_usd;
  find("en-route").textContent = '$' + fuel.en_route_fuel_spend_usd + " paid en route";
  find("distance").textContent = formatMiles.format(trip.estimated_driving_miles) + " mi";
  find("gallons").textContent = formatMiles.format(fuel.gallons_consumed) + " gal";
  find("stop-count").textContent = stops.length + (stops.length === 1 ? " stop" : " stops");
  find("no-stops").hidden = stops.length !== 0;
  find("stops").replaceChildren(...stops.map((stop) => {
    const item = document.createElement("li");
    item.className = "stop";
    const number = document.createElement("button");
    number.className = "stop-number";
    number.textContent = stop.sequence;
    number.type = "button";
    number.setAttribute("aria-label", "Show stop " + stop.sequence + " on map");
    number.addEventListener("click", () => {
      const marker = fuelMarkers.get(stop.sequence);
      marker.openPopup();
    });
    const details = document.createElement("span");
    const name = document.createElement("span");
    name.className = "stop-name";
    name.textContent = stop.name;
    const address = document.createElement("span");
    address.className = "stop-description";
    const estimate = { locality_estimate: " · locality estimate", osm_exit_estimate: " · exit estimate" };
    const source = estimate[stop.location_source] || "";
    address.textContent = stop.city + ", " + stop.state + " · mile " +
      formatMiles.format(stop.route_mile) + source;
    details.append(name, address);
    const price = document.createElement("span");
    price.className = "stop-price";
    price.textContent = '$' + stop.price_per_gallon_usd.toFixed(2) + "/gal";
    item.append(number, details, price);
    return item;
  }));
  find("data-note").textContent = data.data.prices === "sample_prices"
    ? "Sample prices are synthetic. Station access mileage is estimated."
    : "Uses the assessment fuel prices. Station access mileage is estimated.";
  if (mapDownloadUrl) URL.revokeObjectURL(mapDownloadUrl);
  mapDownloadUrl = URL.createObjectURL(new Blob([JSON.stringify(data.map)], { type: "application/geo+json" }));
  find("download").href = mapDownloadUrl;
  find("download").hidden = false;
  find("results").hidden = false;
}

form.addEventListener("input", showRequest);
form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = form.querySelector(".send");
  button.disabled = true;
  status.className = "";
  status.textContent = "Sending…";
  find("placeholder").hidden = true;
  find("error").hidden = true;
  find("results").hidden = true;
  find("copy").hidden = true;
  find("download").hidden = true;
  if (routeLayer) routeLayer.remove();
  try {
    const start = performance.now();
    const response = await fetch(form.action, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(requestBody()),
    });
    const data = await response.json();
    status.textContent = response.status + " · " + Math.round(performance.now() - start) + " ms";
    responseText = JSON.stringify(data, null, 2);
    find("response-json").textContent = data.map
      ? JSON.stringify({ ...data, map: { ...data.map, features: data.map.features.map((feature) =>
        Array.isArray(feature.geometry.coordinates[0])
          ? { ...feature, geometry: { ...feature.geometry, coordinates: "See full JSON or GeoJSON download" } }
          : feature) } }, null, 2)
      : responseText;
    find("copy").hidden = false;
    if (response.ok) setResult(data);
    else {
      status.className = "bad";
      find("error").textContent = data.error.message;
      find("error").hidden = false;
    }
  } catch {
    status.className = "bad";
    status.textContent = "Request failed";
    find("response-json").textContent = "No JSON response.";
    find("error").textContent = "Could not load the API response.";
    find("error").hidden = false;
  } finally {
    button.disabled = false;
  }
});

for (const example of document.querySelectorAll(".examples button")) {
  example.addEventListener("click", () => {
    find("start").value = example.dataset.start;
    find("finish").value = example.dataset.finish;
    showRequest();
  });
}
find("copy").addEventListener("click", async () => {
  await navigator.clipboard.writeText(responseText);
  find("copy").textContent = "Copied";
  setTimeout(() => { find("copy").textContent = "Copy full JSON"; }, 1200);
});
showRequest();
