import client from "./client";

export function getSettings() {
  return client.get("/settings").then((r) => r.data);
}

export function listSourcePresets() {
  return client.get("/source-presets").then((r) => r.data);
}

export function listSources() {
  return client.get("/sources").then((r) => r.data);
}

export function createSource(payload) {
  return client.post("/sources", payload).then((r) => r.data);
}

export function updateSource(id, payload) {
  return client.patch(`/sources/${id}`, payload).then((r) => r.data);
}

export function deleteSource(id) {
  return client.delete(`/sources/${id}`);
}

export function syncSource(id) {
  return client.post(`/sources/${id}/sync`).then((r) => r.data);
}

export function getAiSettings() {
  return client.get("/integrations/ai/settings").then((r) => r.data);
}

export function saveAiSettings(payload) {
  return client.put("/integrations/ai/settings", payload).then((r) => r.data);
}

export function testAiSettings() {
  return client.post("/integrations/ai/test").then((r) => r.data);
}
