import client from "./client";

export function listOrders(params = {}) {
  return client.get("/orders", { params }).then((r) => r.data);
}

export function getOrder(id) {
  return client.get(`/orders/${id}`).then((r) => r.data);
}

export function createOrder(payload) {
  return client.post("/orders", payload).then((r) => r.data);
}

export function analyzeOrder(id) {
  return client.post(`/orders/${id}/analyze`).then((r) => r.data);
}

export function rejectOrder(id, rejected = true) {
  return client.post(`/orders/${id}/reject`, { rejected }).then((r) => r.data);
}

export function convertOrder(id, payload = {}) {
  return client.post(`/orders/${id}/convert`, payload).then((r) => r.data);
}

export function deleteOrder(id) {
  return client.delete(`/orders/${id}`);
}

export function getKworkSettings() {
  return client.get("/integrations/kwork").then((r) => r.data);
}

export function saveKworkSettings(payload) {
  return client.put("/integrations/kwork", payload).then((r) => r.data);
}

export function composeOffer(id, useAi = true) {
  return client
    .post(`/orders/${id}/compose-offer`, null, { params: { use_ai: useAi } })
    .then((r) => r.data);
}

export function submitOffer(id, payload) {
  return client.post(`/orders/${id}/submit-offer`, payload).then((r) => r.data);
}

export function getLatestOfferJob(id) {
  return client.get(`/orders/${id}/offer-jobs/latest`).then((r) => r.data);
}

export function getOfferJob(id, jobId) {
  return client.get(`/orders/${id}/offer-jobs/${jobId}`).then((r) => r.data);
}

export function markOfferSent(id, payload = { sent: true }) {
  return client
    .post(`/orders/${id}/mark-offer-sent`, payload)
    .then((r) => r.data);
}
