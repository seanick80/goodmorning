import { apiFetch } from "./client";

export function fetchNetwork() {
  return apiFetch("/network/");
}

export function fetchNetworkHistory(hours) {
  return apiFetch(`/network/history/?hours=${hours}`);
}
