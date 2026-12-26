import client from "./client";

// --- Connections ---

export function listConnections() {
  return client.get("/channels/connections").then((r) => r.data);
}

export function createConnection(payload) {
  return client.post("/channels/connections", payload).then((r) => r.data);
}

export function updateConnection(id, payload) {
  return client
    .patch(`/channels/connections/${id}`, payload)
    .then((r) => r.data);
}

export function deleteConnection(id) {
  return client.delete(`/channels/connections/${id}`);
}

export function saveConnectionCredentials(id, data) {
  return client
    .put(`/channels/connections/${id}/credentials`, { data })
    .then((r) => r.data);
}

export function revokeConnectionCredentials(id) {
  return client.delete(`/channels/connections/${id}/credentials`);
}

export function checkConnection(id) {
  return client
    .post(`/channels/connections/${id}/check`)
    .then((r) => r.data);
}

export function syncConnection(id) {
  return client
    .post(`/channels/connections/${id}/sync`)
    .then((r) => r.data);
}

export function fetchConnectionFileBlob(id, url) {
  return client
    .get(`/channels/connections/${id}/files`, {
      params: { url },
      responseType: "blob",
    })
    .then((r) => r.data);
}

// --- Telegram auth ---

export function telegramSendCode(id, payload) {
  return client
    .post(`/channels/connections/${id}/telegram/send-code`, payload)
    .then((r) => r.data);
}

export function telegramSignIn(id, payload) {
  return client
    .post(`/channels/connections/${id}/telegram/sign-in`, payload)
    .then((r) => r.data);
}

export function telegramQrStart(id, payload) {
  return client
    .post(`/channels/connections/${id}/telegram/qr/start`, payload)
    .then((r) => r.data);
}

export function telegramQrPoll(id, payload = {}) {
  return client
    .post(`/channels/connections/${id}/telegram/qr/poll`, payload)
    .then((r) => r.data);
}

// --- MAX auth ---

export function maxSendCode(id, payload = {}) {
  return client
    .post(`/channels/connections/${id}/max/send-code`, payload)
    .then((r) => r.data);
}

export function maxSignIn(id, payload) {
  return client
    .post(`/channels/connections/${id}/max/sign-in`, payload)
    .then((r) => r.data);
}

export function maxTokenLogin(id, payload) {
  return client
    .post(`/channels/connections/${id}/max/token-login`, payload)
    .then((r) => r.data);
}

export function maxQrStart(id) {
  return client
    .post(`/channels/connections/${id}/max/qr/start`)
    .then((r) => r.data);
}

export function maxQrPoll(id, payload = {}) {
  return client
    .post(`/channels/connections/${id}/max/qr/poll`, payload)
    .then((r) => r.data);
}

// --- VK auth ---

export function vkTokenLogin(id, payload) {
  return client
    .post(`/channels/connections/${id}/vk/token-login`, payload)
    .then((r) => r.data);
}

export function vkQrStart(id) {
  return client
    .post(`/channels/connections/${id}/vk/qr/start`)
    .then((r) => r.data);
}

export function vkQrPoll(id, payload = {}) {
  return client
    .post(`/channels/connections/${id}/vk/qr/poll`, payload)
    .then((r) => r.data);
}

// --- Conversations ---

export function listConversations(params = {}) {
  return client.get("/channels/conversations", { params }).then((r) => r.data);
}

export function createConversation(payload) {
  return client.post("/channels/conversations", payload).then((r) => r.data);
}

export function linkConversation(id, payload) {
  return client
    .patch(`/channels/conversations/${id}`, payload)
    .then((r) => r.data);
}

export function writeFirst(payload) {
  return client
    .post("/channels/conversations/write-first", payload)
    .then((r) => r.data);
}

export function createTaskFromConversation(id, payload = {}) {
  return client
    .post(`/channels/conversations/${id}/create-task`, payload)
    .then((r) => r.data);
}

export function markConversationRead(id, throughId) {
  return client.post(`/channels/conversations/${id}/read`, null, {
    params: throughId != null ? { through_id: throughId } : undefined,
  });
}

export function markAllConversationsRead() {
  return client.post("/channels/conversations/read-all").then((r) => r.data);
}

export function checkConversationPresence(id) {
  return client
    .post(`/channels/conversations/${id}/presence`)
    .then((r) => r.data);
}

export function listConversationMessages(id, params = {}) {
  return client
    .get(`/channels/conversations/${id}/messages`, { params })
    .then((r) => r.data);
}

export function sendConversationMessage(id, payload) {
  return client
    .post(`/channels/conversations/${id}/messages`, payload)
    .then((r) => r.data);
}
