import { apiFetch } from "./client";

export function fetchNetwork() {
  return apiFetch("/network/");
}
