import client from "./client";

// --- Automations ---

export function listAutomations() {
  return client.get("/integrations/automations").then((r) => r.data);
}

export function createAutomation(payload) {
  return client.post("/integrations/automations", payload).then((r) => r.data);
}

export function updateAutomation(id, payload) {
  return client
    .patch(`/integrations/automations/${id}`, payload)
    .then((r) => r.data);
}

export function deleteAutomation(id) {
  return client.delete(`/integrations/automations/${id}`);
}

// --- Mail ---

export function getMailSettings() {
  return client.get("/integrations/mail/settings").then((r) => r.data);
}

export function saveMailSettings(payload) {
  return client
    .put("/integrations/mail/settings", payload)
    .then((r) => r.data);
}

export function testMailSettings() {
  return client.post("/integrations/mail/test").then((r) => r.data);
}

export function syncMail() {
  return client.post("/integrations/mail/sync").then((r) => r.data);
}

export function listMailMessages(params = {}) {
  return client
    .get("/integrations/mail/messages", { params })
    .then((r) => r.data);
}

export function sendMail(payload) {
  return client.post("/integrations/mail/send", payload).then((r) => r.data);
}

export function listMailTemplates() {
  return client.get("/integrations/mail/templates").then((r) => r.data);
}

export function createMailTemplate(payload) {
  return client
    .post("/integrations/mail/templates", payload)
    .then((r) => r.data);
}

export function updateMailTemplate(id, payload) {
  return client
    .put(`/integrations/mail/templates/${id}`, payload)
    .then((r) => r.data);
}

export function deleteMailTemplate(id) {
  return client.delete(`/integrations/mail/templates/${id}`);
}

export function renderMailTemplate(id, payload = {}) {
  return client
    .post(`/integrations/mail/templates/${id}/render`, payload)
    .then((r) => r.data);
}

// --- Agent ---

export function listAgentTokens() {
  return client.get("/integrations/agent/tokens").then((r) => r.data);
}

export function createAgentToken(payload) {
  return client
    .post("/integrations/agent/tokens", payload)
    .then((r) => r.data);
}

export function deleteAgentToken(id) {
  return client.delete(`/integrations/agent/tokens/${id}`);
}

export function listAgentTriggers() {
  return client.get("/integrations/agent/triggers").then((r) => r.data);
}

export function createAgentTrigger(payload) {
  return client
    .post("/integrations/agent/triggers", payload)
    .then((r) => r.data);
}

export function updateAgentTrigger(id, payload) {
  return client
    .patch(`/integrations/agent/triggers/${id}`, payload)
    .then((r) => r.data);
}

export function deleteAgentTrigger(id) {
  return client.delete(`/integrations/agent/triggers/${id}`);
}

export function listAgentJobs(params = {}) {
  return client
    .get("/integrations/agent/jobs", { params })
    .then((r) => r.data);
}
