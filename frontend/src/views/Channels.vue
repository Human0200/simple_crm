<template>
  <div class="channels-page">
    <header class="page-header">
      <div class="header-left">
        <router-link to="/" class="back-link">← К доске</router-link>
        <h1>Диалоги</h1>
      </div>

      <div class="header-toolbar">
        <select
          v-model="channelFilter"
          class="toolbar-select"
          aria-label="Фильтр по каналу"
        >
          <option value="">Все каналы</option>
          <option
            v-for="conn in connections"
            :key="conn.id"
            :value="String(conn.id)"
          >
            {{ conn.label }} ({{ providerLabel(conn.provider) }})
          </option>
        </select>

        <button
          type="button"
          class="btn secondary"
          :disabled="busy || conversations.length === 0"
          @click="handleMarkAllRead"
        >
          Прочитать всё
        </button>

        <button
          type="button"
          class="btn secondary"
          :disabled="loading"
          @click="refreshAll"
        >
          {{ loading ? "Обновление…" : "Обновить" }}
        </button>

        <button
          type="button"
          class="btn"
          :disabled="connections.length === 0"
          @click="openWriteFirstModal"
        >
          Написать первым
        </button>
      </div>
    </header>

    <div v-if="notice" class="banner banner-success">
      <span>{{ notice }}</span>
      <button
        v-if="lastCreatedTaskId"
        type="button"
        class="inline-link-btn"
        @click="openTaskOnBoard(lastCreatedTaskId)"
      >
        Открыть задачу #{{ lastCreatedTaskId }} →
      </button>
      <button
        type="button"
        class="banner-close"
        aria-label="Закрыть"
        @click="clearNotice"
      >
        ×
      </button>
    </div>

    <div v-if="pageError" class="banner banner-error">
      <span>{{ pageError }}</span>
      <button
        type="button"
        class="banner-close"
        aria-label="Закрыть"
        @click="pageError = ''"
      >
        ×
      </button>
    </div>

    <div class="chat-layout">
      <!-- Left column: Conversations list -->
      <aside class="chat-sidebar">
        <div class="sidebar-search">
          <input
            v-model="searchQuery"
            type="search"
            class="search-input"
            placeholder="Поиск диалога по названию…"
            aria-label="Поиск диалогов"
          />
        </div>

        <div class="chat-list">
          <div v-if="loading && conversations.length === 0" class="list-empty">
            Загрузка диалогов…
          </div>

          <button
            v-for="chat in filteredConversations"
            :key="chat.id"
            type="button"
            class="chat-item"
            :class="{ active: selected?.id === chat.id }"
            @click="selectConversation(chat)"
          >
            <div class="chat-item-top">
              <span class="chat-item-title">{{ chat.title || chat.external_id }}</span>
              <span v-if="chat.unread > 0" class="unread-badge">
                {{ chat.unread > 99 ? "99+" : chat.unread }}
              </span>
            </div>

            <div class="chat-item-meta">
              <span class="provider-pill" :class="'provider-' + (connectionById(chat.connection_id)?.provider || 'other')">
                {{ connectionLabel(chat.connection_id) }}
              </span>
              <span class="chat-time">{{ formatDate(chat.updated_at) }}</span>
            </div>

            <div v-if="chat.client_id || chat.task_id" class="chat-item-tags">
              <span v-if="chat.client_id" class="link-tag tag-client">
                {{ clientName(chat.client_id) }}
              </span>
              <span v-if="chat.task_id" class="link-tag tag-task">
                Задача #{{ chat.task_id }}
              </span>
            </div>
          </button>

          <div v-if="!loading && filteredConversations.length === 0" class="list-empty">
            <p class="empty-title">
              {{
                conversations.length > 0
                  ? "Нет диалогов по текущему фильтру"
                  : "Диалогов пока нет"
              }}
            </p>
            <p class="muted">
              {{
                conversations.length > 0
                  ? "Измените поисковый запрос или фильтр канала."
                  : "Подключите канал и выполните синхронизацию или напишите первым."
              }}
            </p>
          </div>
        </div>
      </aside>

      <!-- Right column: Active thread -->
      <section v-if="selected" class="chat-main">
        <div class="thread-header">
          <div class="thread-title-block">
            <div class="thread-title-row">
              <h2>{{ selected.title || selected.external_id }}</h2>
              <span
                v-if="selectedConnection"
                class="provider-pill"
                :class="'provider-' + selectedConnection.provider"
              >
                {{ selectedConnection.label }} · {{ providerLabel(selectedConnection.provider) }}
              </span>
            </div>

            <div
              v-if="canCheckPresence"
              class="presence-row"
            >
              <span
                class="presence-text"
                :title="presenceState?.observed_at ? formatDate(presenceState.observed_at) : undefined"
              >
                {{ presenceLabel(presenceState) }}
              </span>
              <button
                type="button"
                class="btn-link"
                :disabled="presenceLoading"
                @click="handleCheckPresence"
              >
                {{ presenceLoading ? "Проверка…" : "Проверить статус" }}
              </button>
              <span v-if="presenceError" class="presence-err">{{ presenceError }}</span>
            </div>
          </div>

          <div class="thread-actions">
            <button
              v-if="canSyncSelected"
              type="button"
              class="btn secondary"
              :disabled="syncing || !selectedConnection?.enabled"
              @click="handleSyncSelected"
            >
              {{ syncing ? "Синхронизация…" : "Синхронизировать" }}
            </button>
          </div>
        </div>

        <!-- CRM Link bar -->
        <div class="crm-link-bar">
          <select
            v-model="linksForm.client_id"
            class="link-select"
            aria-label="Связанный клиент"
          >
            <option value="">Клиент не выбран</option>
            <option
              v-for="cl in clients"
              :key="cl.id"
              :value="String(cl.id)"
            >
              {{ cl.name }}{{ cl.company ? ` (${cl.company})` : "" }}
            </option>
          </select>

          <select
            v-model="linksForm.task_id"
            class="link-select"
            aria-label="Связанная задача"
          >
            <option value="">Задача не выбрана</option>
            <option
              v-for="t in filteredLinkTasks"
              :key="t.id"
              :value="String(t.id)"
            >
              #{{ t.id }} {{ t.title }}
            </option>
          </select>

          <button
            type="button"
            class="btn secondary btn-sm"
            :disabled="linking"
            @click="handleLinkConversation"
          >
            {{ linking ? "Сохранение…" : "Связать" }}
          </button>

          <button
            v-if="!selected.task_id && canCreateTask"
            type="button"
            class="btn btn-sm"
            :disabled="creatingTask"
            @click="handleCreateTask"
          >
            {{ creatingTask ? "Создание…" : "Создать задачу" }}
          </button>

          <button
            v-if="selected.task_id"
            type="button"
            class="btn secondary btn-sm"
            @click="openTaskOnBoard(selected.task_id)"
          >
            Открыть задачу #{{ selected.task_id }}
          </button>
        </div>

        <!-- Messages list -->
        <div ref="messagesContainer" class="chat-messages">
          <div v-if="messagesLoading && messages.length === 0" class="list-empty">
            Загрузка сообщений…
          </div>

          <div
            v-for="m in messages"
            :key="m.id"
            class="message-bubble"
            :class="m.direction === 'out' ? 'bubble-out' : 'bubble-in'"
          >
            <div class="message-body">
              <template
                v-for="(part, idx) in parseMessageParts(m.body || '')"
                :key="idx"
              >
                <p v-if="part.type === 'text' && part.text" class="msg-text">
                  {{ part.text }}
                </p>

                <div v-else-if="part.type === 'image'" class="msg-media">
                  <template v-if="isKworkFileUrl(part.url)">
                    <a
                      v-if="mediaCache[mediaKey(selected.connection_id, part.url)]"
                      :href="mediaCache[mediaKey(selected.connection_id, part.url)]"
                      target="_blank"
                      rel="noopener noreferrer"
                      class="media-image-link"
                    >
                      <img
                        :src="mediaCache[mediaKey(selected.connection_id, part.url)]"
                        :alt="part.name || 'Изображение'"
                        class="media-image"
                      />
                    </a>
                    <button
                      v-else
                      type="button"
                      class="media-file-btn"
                      @click="openKworkMedia(selected.connection_id, part)"
                    >
                      🖼 {{ part.name || "Загрузить изображение" }}
                    </button>
                  </template>
                  <a
                    v-else-if="safeHttpUrl(part.url)"
                    :href="safeHttpUrl(part.url)"
                    target="_blank"
                    rel="noopener noreferrer"
                    class="media-ext-link"
                  >
                    🖼 {{ part.name || part.url }} ↗
                  </a>
                  <span v-else class="muted">{{ part.name || "Изображение" }}</span>
                </div>

                <div v-else-if="part.type === 'file'" class="msg-media">
                  <template v-if="isKworkFileUrl(part.url)">
                    <a
                      v-if="mediaCache[mediaKey(selected.connection_id, part.url)]"
                      :href="mediaCache[mediaKey(selected.connection_id, part.url)]"
                      :download="part.name || 'file'"
                      target="_blank"
                      rel="noopener noreferrer"
                      class="media-file-link"
                    >
                      📎 {{ part.name || "Файл" }}
                    </a>
                    <button
                      v-else
                      type="button"
                      class="media-file-btn"
                      @click="openKworkMedia(selected.connection_id, part)"
                    >
                      📎 {{ part.name || "Скачать файл" }}
                    </button>
                  </template>
                  <a
                    v-else-if="safeHttpUrl(part.url)"
                    :href="safeHttpUrl(part.url)"
                    target="_blank"
                    rel="noopener noreferrer"
                    class="media-ext-link"
                  >
                    📎 {{ part.name || part.url }} ↗
                  </a>
                  <span v-else class="muted">{{ part.name || "Файл" }}</span>
                </div>
              </template>
            </div>

            <div class="message-meta">
              <span>{{ formatDate(m.sent_at) }}</span>
              <span v-if="m.direction === 'out' || m.status === 'received'" class="message-status">
                · {{ messageStatusLabel(m.status) }}
              </span>
            </div>

            <div v-if="m.error" class="message-error-banner">
              {{ m.error }}
            </div>
          </div>

          <div v-if="!messagesLoading && messages.length === 0" class="list-empty">
            История сообщений пуста.
          </div>
        </div>

        <!-- Composer -->
        <form class="chat-composer" @submit.prevent="handleSendMessage">
          <div v-if="!canSendInSelected" class="composer-hint">
            {{ sendDisabledReason }}
          </div>
          <div class="composer-row">
            <textarea
              v-model="draft"
              rows="2"
              maxlength="4000"
              class="composer-input"
              placeholder="Введите сообщение… (Ctrl+Enter для отправки)"
              aria-label="Текст сообщения"
              :disabled="!canSendInSelected || sending"
              @keydown.ctrl.enter.prevent="handleSendMessage"
              @keydown.meta.enter.prevent="handleSendMessage"
            ></textarea>
            <button
              type="submit"
              class="btn composer-send"
              :disabled="!canSendInSelected || sending || !draft.trim()"
            >
              {{ sending ? "Отправка…" : "Отправить" }}
            </button>
          </div>
        </form>
      </section>

      <section v-else class="chat-empty-state">
        <div class="empty-inner">
          <h3>Выберите диалог</h3>
          <p class="muted">
            Выберите переписку слева, чтобы прочитать сообщения, связать её с клиентом или задачей и ответить.
          </p>
        </div>
      </section>
    </div>

    <!-- Write-First Modal -->
    <div
      v-if="showWriteFirst"
      class="overlay"
      @click.self="closeWriteFirstModal"
    >
      <form class="modal" @submit.prevent="submitWriteFirst">
        <div class="modal-header">
          <h2>Написать первым</h2>
          <button
            type="button"
            class="close-btn"
            aria-label="Закрыть"
            @click="closeWriteFirstModal"
          >
            ×
          </button>
        </div>

        <div class="mode-toggle">
          <button
            type="button"
            class="mode-btn"
            :class="{ active: writeFirstForm.mode === 'client' }"
            @click="switchWriteFirstMode('client')"
          >
            Из клиента
          </button>
          <button
            type="button"
            class="mode-btn"
            :class="{ active: writeFirstForm.mode === 'manual' }"
            @click="switchWriteFirstMode('manual')"
          >
            Вручную по ID
          </button>
        </div>

        <label class="field">
          <span>Подключение *</span>
          <select v-model="writeFirstForm.connection_id" required>
            <option value="" disabled>Выберите подключение</option>
            <option
              v-for="conn in writeFirstConnections"
              :key="conn.id"
              :value="String(conn.id)"
            >
              {{ conn.label }} ({{ providerLabel(conn.provider) }})
            </option>
          </select>
        </label>

        <template v-if="writeFirstForm.mode === 'client'">
          <p v-if="writeFirstConnections.length === 0" class="error-text">
            Нет активных настроенных подключений Telegram, MAX или VK с поддержкой отправки.
          </p>

          <label class="field">
            <span>Клиент</span>
            <select v-model="writeFirstForm.client_id">
              <option value="">Не выбран (указать получателя вручную)</option>
              <option
                v-for="cl in clients"
                :key="cl.id"
                :value="String(cl.id)"
              >
                {{ formatClientOption(cl) }}
              </option>
            </select>
          </label>

          <label class="field">
            <span>Получатель (необязательно, переопределяет контакт клиента)</span>
            <input
              v-model="writeFirstForm.peer"
              type="text"
              maxlength="200"
              placeholder="@username, телефон, MAX id или VK id"
            />
          </label>

          <label class="field">
            <span>Связать с задачей (необязательно)</span>
            <select v-model="writeFirstForm.task_id">
              <option value="">Без задачи</option>
              <option
                v-for="t in filteredWriteFirstTasks"
                :key="t.id"
                :value="String(t.id)"
              >
                #{{ t.id }} {{ t.title }}
              </option>
            </select>
          </label>

          <label class="field">
            <span>Первое сообщение (необязательно)</span>
            <textarea
              v-model="writeFirstForm.body"
              rows="3"
              maxlength="4000"
              placeholder="Оставьте пустым, чтобы только создать диалог"
            ></textarea>
          </label>
        </template>

        <template v-else>
          <label class="field">
            <span>Внешний ID диалога *</span>
            <input
              v-model="writeFirstForm.external_id"
              type="text"
              maxlength="255"
              placeholder="Например: @username или числовой ID"
              required
            />
          </label>

          <label class="field">
            <span>Название диалога (необязательно)</span>
            <input
              v-model="writeFirstForm.title"
              type="text"
              maxlength="500"
              placeholder="Если пусто — используется внешний ID"
            />
          </label>
        </template>

        <p v-if="writeFirstError" class="error-text">{{ writeFirstError }}</p>

        <div class="modal-actions">
          <button
            type="button"
            class="btn secondary"
            @click="closeWriteFirstModal"
          >
            Отмена
          </button>
          <button
            type="submit"
            class="btn"
            :disabled="
              writeFirstLoading ||
              !writeFirstForm.connection_id ||
              (writeFirstForm.mode === 'client' && writeFirstConnections.length === 0)
            "
          >
            {{
              writeFirstLoading
                ? "Выполнение…"
                : writeFirstForm.mode === "client"
                  ? "Написать"
                  : "Создать диалог"
            }}
          </button>
        </div>
      </form>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { useAuthStore } from "../stores/auth";
import { useUnreadStore } from "../stores/unread";
import { onRealtimeEvent } from "../realtime";
import { listClients } from "../api/clients";
import { listTasks } from "../api/tasks";
import {
  checkConversationPresence,
  createConversation,
  createTaskFromConversation,
  fetchConnectionFileBlob,
  linkConversation,
  listConnections,
  listConversationMessages,
  listConversations,
  markAllConversationsRead,
  markConversationRead,
  sendConversationMessage,
  syncConnection,
  writeFirst,
} from "../api/channels";

const CHANNEL_FILTER_KEY = "simple_crm.dialogs.channel_filter";
const SELECTED_ID_KEY = "simple_crm.dialogs.selected_id";

const PROVIDER_LABELS = {
  kwork: "Kwork",
  telegram: "Telegram",
  max: "MAX",
  vk: "VK",
  fl: "FL.ru",
  workspace: "Workspace",
};

const MESSAGE_STATUS_LABELS = {
  queued: "Отправляется",
  sending: "Отправляется",
  pending: "Отправляется",
  sent: "Отправлено",
  failed: "Доставка не подтверждена",
  unknown: "Доставка не подтверждена",
  received: "Получено",
};

const KWORK_MEDIA_RE = /\[(изображение|файл):\s*([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g;

const router = useRouter();
const auth = useAuthStore();
const unreadStore = useUnreadStore();

const connections = ref([]);
const conversations = ref([]);
const clients = ref([]);
const tasks = ref([]);

const selected = ref(null);
const messages = ref([]);
const messagesContainer = ref(null);

const searchQuery = ref("");
const channelFilter = ref(readStorage(CHANNEL_FILTER_KEY, ""));

const loading = ref(false);
const busy = ref(false);
const messagesLoading = ref(false);
const sending = ref(false);
const linking = ref(false);
const creatingTask = ref(false);
const syncing = ref(false);
const presenceLoading = ref(false);

const pageError = ref("");
const notice = ref("");
const lastCreatedTaskId = ref(null);

const presenceState = ref(null);
const presenceError = ref("");

const linksForm = ref({
  client_id: "",
  task_id: "",
});

const draft = ref("");

// Write-First modal state
const showWriteFirst = ref(false);
const writeFirstLoading = ref(false);
const writeFirstError = ref("");
const writeFirstForm = ref({
  mode: "client",
  connection_id: "",
  client_id: "",
  peer: "",
  task_id: "",
  body: "",
  external_id: "",
  title: "",
});

// Kwork authenticated media blob cache
const mediaCache = ref({});
const mediaInFlight = new Map();

let unsubscribeRealtime = null;

function readStorage(key, fallback = "") {
  try {
    const val = localStorage.getItem(key);
    return val !== null ? val : fallback;
  } catch {
    return fallback;
  }
}

function writeStorage(key, value) {
  try {
    if (value === null || value === undefined || value === "") {
      localStorage.removeItem(key);
    } else {
      localStorage.setItem(key, String(value));
    }
  } catch {
    // ignore storage quota / privacy mode errors
  }
}

function extractError(err, fallback = "Произошла ошибка") {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string" && detail.trim()) {
    return detail;
  }
  if (Array.isArray(detail) && detail.length > 0) {
    return detail.map((d) => d?.msg || String(d)).join("; ");
  }
  return err?.message || fallback;
}

function generateClientKey() {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  const part1 = Date.now().toString(36);
  const part2 = Math.random().toString(36).slice(2, 12);
  const part3 = Math.random().toString(36).slice(2, 12);
  return `ck_${part1}_${part2}_${part3}`;
}

function providerLabel(provider) {
  return PROVIDER_LABELS[provider] || provider || "Канал";
}

function connectionById(id) {
  return connections.value.find((c) => Number(c.id) === Number(id)) || null;
}

function connectionLabel(id) {
  const conn = connectionById(id);
  if (!conn) return `Канал #${id}`;
  return conn.label || providerLabel(conn.provider);
}

function clientName(clientId) {
  const cl = clients.value.find((c) => Number(c.id) === Number(clientId));
  return cl ? cl.name : `Клиент #${clientId}`;
}

function formatDate(value) {
  if (!value) return "";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  return d.toLocaleString("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function messageStatusLabel(status) {
  return MESSAGE_STATUS_LABELS[status] || status || "";
}

function presenceLabel(value) {
  if (!value) return "Статус не проверялся";
  if (value.state === "online") {
    if (value.expires_at && new Date(value.expires_at).getTime() <= Date.now()) {
      return "Статус требует обновления";
    }
    return "В сети";
  }
  if (value.state === "offline" && value.last_seen) {
    return `Был(а) в сети: ${formatDate(value.last_seen)}`;
  }
  const map = {
    recently: "Был(а) недавно",
    last_week: "Был(а) на этой неделе",
    last_month: "Был(а) в этом месяце",
    hidden: "Время посещения скрыто",
    unavailable: "Статус недоступен",
  };
  return map[value.state] || "Статус недоступен";
}

function safeHttpUrl(raw) {
  if (!raw || typeof raw !== "string") return "";
  try {
    const parsed = new URL(raw);
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return parsed.href;
    }
  } catch {
    return "";
  }
  return "";
}

function isKworkFileUrl(url) {
  return typeof url === "string" && url.startsWith("https://kwork.ru/files/");
}

function mediaKey(connectionId, url) {
  return `${connectionId}|${url}`;
}

function parseMessageParts(body) {
  if (!body) return [];
  const parts = [];
  let lastIndex = 0;
  KWORK_MEDIA_RE.lastIndex = 0;
  let match;
  while ((match = KWORK_MEDIA_RE.exec(body)) !== null) {
    if (match.index > lastIndex) {
      parts.push({ type: "text", text: body.slice(lastIndex, match.index) });
    }
    parts.push({
      type: match[1] === "изображение" ? "image" : "file",
      name: match[2].trim(),
      url: match[3],
    });
    lastIndex = match.index + match[0].length;
  }
  if (lastIndex < body.length) {
    parts.push({ type: "text", text: body.slice(lastIndex) });
  }
  return parts.length ? parts : [{ type: "text", text: body }];
}

async function resolveKworkMedia(connectionId, url) {
  if (!connectionId || !isKworkFileUrl(url)) return "";
  const key = mediaKey(connectionId, url);
  if (mediaCache.value[key]) return mediaCache.value[key];
  if (mediaInFlight.has(key)) return mediaInFlight.get(key);

  const promise = fetchConnectionFileBlob(connectionId, url)
    .then((blob) => {
      const objectUrl = URL.createObjectURL(blob);
      mediaCache.value = { ...mediaCache.value, [key]: objectUrl };
      return objectUrl;
    })
    .catch(() => "")
    .finally(() => {
      mediaInFlight.delete(key);
    });

  mediaInFlight.set(key, promise);
  return promise;
}

async function hydrateMessagesMedia(connectionId, msgList) {
  if (!connectionId || !Array.isArray(msgList)) return;
  const conn = connectionById(connectionId);
  if (conn && conn.provider !== "kwork") return;
  const tasksToLoad = [];
  for (const m of msgList) {
    for (const part of parseMessageParts(m.body || "")) {
      if ((part.type === "image" || part.type === "file") && isKworkFileUrl(part.url)) {
        tasksToLoad.push(resolveKworkMedia(connectionId, part.url));
      }
    }
  }
  if (tasksToLoad.length > 0) {
    await Promise.allSettled(tasksToLoad);
  }
}

async function openKworkMedia(connectionId, part) {
  if (!part?.url) return;
  const blobUrl = await resolveKworkMedia(connectionId, part.url);
  if (blobUrl) {
    window.open(blobUrl, "_blank", "noopener,noreferrer");
  } else {
    pageError.value = "Не удалось загрузить файл с Kwork.";
  }
}

const filteredConversations = computed(() => {
  const q = searchQuery.value.trim().toLowerCase();
  const filterConnId = channelFilter.value ? Number(channelFilter.value) : null;
  return conversations.value.filter((c) => {
    if (filterConnId !== null && Number(c.connection_id) !== filterConnId) {
      return false;
    }
    if (q) {
      const title = String(c.title || c.external_id || "").toLowerCase();
      if (!title.includes(q)) return false;
    }
    return true;
  });
});

const selectedConnection = computed(() =>
  selected.value ? connectionById(selected.value.connection_id) : null
);

const canCheckPresence = computed(
  () =>
    Boolean(
      selectedConnection.value &&
        selectedConnection.value.provider === "telegram" &&
        selectedConnection.value.configured &&
        selectedConnection.value.enabled
    )
);

const canSyncSelected = computed(
  () => Boolean(auth.user?.is_admin && selectedConnection.value?.configured)
);

const canCreateTask = computed(() =>
  Boolean(auth.user?.is_admin || auth.capabilities?.can_create)
);

const canSendInSelected = computed(() => {
  const conn = selectedConnection.value;
  return Boolean(conn?.capabilities?.send && conn?.enabled && conn?.configured);
});

const sendDisabledReason = computed(() => {
  const conn = selectedConnection.value;
  if (!conn) return "Подключение недоступно.";
  if (!conn.capabilities?.send) {
    return "Отправка сообщений для этой площадки не поддерживается.";
  }
  if (!conn.configured) {
    return "Подключение не авторизовано. Настройте учётные данные в разделе «Интеграции».";
  }
  if (!conn.enabled) {
    return "Подключение приостановлено.";
  }
  return "";
});

const filteredLinkTasks = computed(() => {
  const clientId = linksForm.value.client_id ? Number(linksForm.value.client_id) : null;
  if (!clientId) return tasks.value;
  return tasks.value.filter(
    (t) => !t.client_id || Number(t.client_id) === clientId
  );
});

const sendableWriteFirstConnections = computed(() =>
  connections.value.filter(
    (c) =>
      ["telegram", "max", "vk"].includes(c.provider) &&
      c.enabled &&
      c.configured &&
      c.capabilities?.send
  )
);

const writeFirstConnections = computed(() =>
  writeFirstForm.value.mode === "client"
    ? sendableWriteFirstConnections.value
    : connections.value
);

const filteredWriteFirstTasks = computed(() => {
  const clientId = writeFirstForm.value.client_id
    ? Number(writeFirstForm.value.client_id)
    : null;
  if (!clientId) return tasks.value;
  return tasks.value.filter(
    (t) => !t.client_id || Number(t.client_id) === clientId
  );
});

function formatClientOption(cl) {
  const hints = [cl.telegram, cl.phone, cl.vk_id, cl.max_id].filter(Boolean);
  return hints.length ? `${cl.name} (${hints.slice(0, 2).join(", ")})` : cl.name;
}

function clearNotice() {
  notice.value = "";
  lastCreatedTaskId.value = null;
}

function scrollToBottom() {
  nextTick(() => {
    const el = messagesContainer.value;
    if (el) {
      el.scrollTop = el.scrollHeight;
    }
  });
}

function syncLinksForm(chat) {
  linksForm.value = {
    client_id: chat?.client_id ? String(chat.client_id) : "",
    task_id: chat?.task_id ? String(chat.task_id) : "",
  };
}

async function loadMessages(conversationId, { autoScroll = true } = {}) {
  messagesLoading.value = true;
  try {
    const data = await listConversationMessages(conversationId);
    if (selected.value && Number(selected.value.id) === Number(conversationId)) {
      messages.value = data || [];
      if (autoScroll) scrollToBottom();
      void hydrateMessagesMedia(selected.value.connection_id, messages.value);
    }
  } catch (err) {
    pageError.value = extractError(err, "Не удалось загрузить сообщения");
  } finally {
    messagesLoading.value = false;
  }
}

async function selectConversation(chat) {
  if (!chat) return;
  pageError.value = "";
  presenceState.value = null;
  presenceError.value = "";
  selected.value = chat;
  writeStorage(SELECTED_ID_KEY, chat.id);
  syncLinksForm(chat);
  draft.value = "";

  await loadMessages(chat.id);

  if (selected.value && Number(selected.value.id) === Number(chat.id)) {
    presenceState.value = chat.presence || null;
  }

  if (chat.unread > 0) {
    try {
      await markConversationRead(chat.id);
      chat.unread = 0;
      await unreadStore.refreshChannelsUnread();
    } catch {
      // non-fatal
    }
  }
}

async function loadInitialData() {
  loading.value = true;
  pageError.value = "";
  try {
    const [conns, convs, cls, tsks] = await Promise.all([
      listConnections(),
      listConversations(),
      listClients().catch(() => []),
      listTasks().catch(() => []),
    ]);
    connections.value = conns || [];
    conversations.value = convs || [];
    clients.value = cls || [];
    tasks.value = tsks || [];

    if (
      channelFilter.value &&
      !connections.value.some((c) => String(c.id) === String(channelFilter.value))
    ) {
      channelFilter.value = "";
      writeStorage(CHANNEL_FILTER_KEY, "");
    }

    if (selected.value) {
      const updated = conversations.value.find(
        (c) => Number(c.id) === Number(selected.value.id)
      );
      if (updated) {
        selected.value = updated;
        syncLinksForm(updated);
      } else {
        selected.value = null;
        messages.value = [];
      }
    } else {
      const rememberedId = readStorage(SELECTED_ID_KEY, "");
      if (rememberedId) {
        const match = filteredConversations.value.find(
          (c) => String(c.id) === String(rememberedId)
        );
        if (match) {
          await selectConversation(match);
        }
      }
    }
  } catch (err) {
    pageError.value = extractError(err, "Не удалось загрузить диалоги");
  } finally {
    loading.value = false;
  }
}

async function refreshAll() {
  await loadInitialData();
  if (selected.value) {
    await loadMessages(selected.value.id, { autoScroll: false });
  }
  await unreadStore.refreshChannelsUnread();
}

async function handleMarkAllRead() {
  busy.value = true;
  pageError.value = "";
  clearNotice();
  try {
    await markAllConversationsRead();
    conversations.value = conversations.value.map((c) => ({ ...c, unread: 0 }));
    if (selected.value) {
      selected.value = { ...selected.value, unread: 0 };
    }
    await unreadStore.refreshChannelsUnread();
    notice.value = "Все диалоги отмечены прочитанными";
  } catch (err) {
    pageError.value = extractError(err, "Не удалось отметить диалоги прочитанными");
  } finally {
    busy.value = false;
  }
}

async function handleCheckPresence() {
  if (!selected.value || !canCheckPresence.value) return;
  presenceLoading.value = true;
  presenceError.value = "";
  const targetId = selected.value.id;
  try {
    const res = await checkConversationPresence(targetId);
    if (selected.value && Number(selected.value.id) === Number(targetId)) {
      presenceState.value = res;
      selected.value.presence = res;
    }
  } catch (err) {
    presenceError.value = extractError(err, "Не удалось проверить статус");
  } finally {
    presenceLoading.value = false;
  }
}

async function handleSyncSelected() {
  if (!canSyncSelected.value || !selectedConnection.value) return;
  syncing.value = true;
  pageError.value = "";
  clearNotice();
  try {
    const res = await syncConnection(selectedConnection.value.id);
    await refreshAll();
    notice.value = `Синхронизация завершена. Диалогов: ${res?.dialogs ?? 0}.`;
  } catch (err) {
    pageError.value = extractError(err, "Ошибка синхронизации канала");
  } finally {
    syncing.value = false;
  }
}

async function handleLinkConversation() {
  if (!selected.value) return;
  linking.value = true;
  pageError.value = "";
  clearNotice();
  try {
    const payload = {
      client_id: linksForm.value.client_id ? Number(linksForm.value.client_id) : null,
      task_id: linksForm.value.task_id ? Number(linksForm.value.task_id) : null,
    };
    const updated = await linkConversation(selected.value.id, payload);
    selected.value = { ...selected.value, ...updated };
    conversations.value = conversations.value.map((c) =>
      Number(c.id) === Number(updated.id) ? { ...c, ...updated } : c
    );
    syncLinksForm(selected.value);
    notice.value = "Связи диалога сохранены";
  } catch (err) {
    pageError.value = extractError(err, "Не удалось сохранить связи");
  } finally {
    linking.value = false;
  }
}

async function handleCreateTask() {
  if (!selected.value || !canCreateTask.value) return;
  creatingTask.value = true;
  pageError.value = "";
  clearNotice();
  try {
    const res = await createTaskFromConversation(selected.value.id);
    const conv = res?.conversation || {};
    const taskId = res?.task?.id || conv.task_id || null;
    selected.value = {
      ...selected.value,
      ...conv,
      task_id: taskId,
      client_id: conv.client_id ?? res?.client?.id ?? selected.value.client_id,
    };
    conversations.value = conversations.value.map((c) =>
      Number(c.id) === Number(selected.value.id) ? { ...c, ...selected.value } : c
    );
    syncLinksForm(selected.value);

    const [cls, tsks] = await Promise.all([
      listClients().catch(() => clients.value),
      listTasks().catch(() => tasks.value),
    ]);
    clients.value = cls || clients.value;
    tasks.value = tsks || tasks.value;

    lastCreatedTaskId.value = taskId;
    notice.value = res?.created
      ? `Создана задача #${taskId} из диалога`
      : `Диалог привязан к задаче #${taskId}`;
  } catch (err) {
    pageError.value = extractError(err, "Не удалось создать задачу из диалога");
  } finally {
    creatingTask.value = false;
  }
}

function openTaskOnBoard(taskId) {
  if (!taskId) return;
  router.push({ name: "board", query: { task: String(taskId) } });
}

async function handleSendMessage() {
  if (!selected.value || !canSendInSelected.value || sending.value) return;
  const text = draft.value.trim();
  if (!text) return;

  sending.value = true;
  pageError.value = "";
  clearNotice();
  const convId = selected.value.id;
  try {
    const result = await sendConversationMessage(convId, {
      body: text,
      client_key: generateClientKey(),
    });
    draft.value = "";
    await loadMessages(convId, { autoScroll: true });
    const convs = await listConversations().catch(() => null);
    if (convs) {
      conversations.value = convs;
      const updated = convs.find((c) => Number(c.id) === Number(convId));
      if (updated) selected.value = updated;
    }
    if (result?.status && result.status !== "sent") {
      notice.value =
        "Доставка не подтверждена. Проверьте диалог на площадке перед повторной отправкой.";
    }
  } catch (err) {
    pageError.value = extractError(err, "Не удалось отправить сообщение");
  } finally {
    sending.value = false;
  }
}

function openWriteFirstModal() {
  writeFirstError.value = "";
  const defaultMode =
    sendableWriteFirstConnections.value.length > 0 ? "client" : "manual";
  const defaultConn =
    defaultMode === "client"
      ? sendableWriteFirstConnections.value[0]?.id
      : connections.value[0]?.id;
  writeFirstForm.value = {
    mode: defaultMode,
    connection_id: defaultConn ? String(defaultConn) : "",
    client_id: "",
    peer: "",
    task_id: "",
    body: "",
    external_id: "",
    title: "",
  };
  showWriteFirst.value = true;
}

function closeWriteFirstModal() {
  showWriteFirst.value = false;
  writeFirstError.value = "";
}

function switchWriteFirstMode(mode) {
  writeFirstForm.value.mode = mode;
  writeFirstError.value = "";
  const list =
    mode === "client" ? sendableWriteFirstConnections.value : connections.value;
  if (!list.some((c) => String(c.id) === String(writeFirstForm.value.connection_id))) {
    writeFirstForm.value.connection_id = list[0] ? String(list[0].id) : "";
  }
}

async function submitWriteFirst() {
  writeFirstError.value = "";
  if (!writeFirstForm.value.connection_id) {
    writeFirstError.value = "Выберите подключение";
    return;
  }
  writeFirstLoading.value = true;
  try {
    let targetConvId = null;
    if (writeFirstForm.value.mode === "client") {
      const payload = {
        connection_id: Number(writeFirstForm.value.connection_id),
        client_id: writeFirstForm.value.client_id
          ? Number(writeFirstForm.value.client_id)
          : null,
        peer: writeFirstForm.value.peer.trim() || null,
        task_id: writeFirstForm.value.task_id
          ? Number(writeFirstForm.value.task_id)
          : null,
        body: writeFirstForm.value.body.trim(),
        client_key: generateClientKey(),
      };
      const res = await writeFirst(payload);
      targetConvId = res?.conversation?.id || null;
    } else {
      const extId = writeFirstForm.value.external_id.trim();
      const title = writeFirstForm.value.title.trim() || extId;
      const res = await createConversation({
        connection_id: Number(writeFirstForm.value.connection_id),
        external_id: extId,
        title,
      });
      targetConvId = res?.id || null;
    }

    closeWriteFirstModal();
    const convs = await listConversations();
    conversations.value = convs || [];
    if (targetConvId) {
      const created = conversations.value.find(
        (c) => Number(c.id) === Number(targetConvId)
      );
      if (created) {
        if (
          channelFilter.value &&
          Number(channelFilter.value) !== Number(created.connection_id)
        ) {
          channelFilter.value = "";
        }
        await selectConversation(created);
      }
    }
  } catch (err) {
    writeFirstError.value = extractError(err, "Не удалось создать диалог");
  } finally {
    writeFirstLoading.value = false;
  }
}

watch(channelFilter, (val) => {
  writeStorage(CHANNEL_FILTER_KEY, val);
  if (
    selected.value &&
    val &&
    Number(selected.value.connection_id) !== Number(val)
  ) {
    selected.value = null;
    messages.value = [];
    presenceState.value = null;
    presenceError.value = "";
  }
});

watch(
  () => linksForm.value.client_id,
  (newClientId) => {
    if (!newClientId || !linksForm.value.task_id) return;
    const task = tasks.value.find(
      (t) => String(t.id) === String(linksForm.value.task_id)
    );
    if (task && task.client_id && String(task.client_id) !== String(newClientId)) {
      linksForm.value.task_id = "";
    }
  }
);

watch(
  () => writeFirstForm.value.client_id,
  (newClientId) => {
    if (!newClientId || !writeFirstForm.value.task_id) return;
    const task = tasks.value.find(
      (t) => String(t.id) === String(writeFirstForm.value.task_id)
    );
    if (task && task.client_id && String(task.client_id) !== String(newClientId)) {
      writeFirstForm.value.task_id = "";
    }
  }
);

onMounted(() => {
  void loadInitialData();

  unsubscribeRealtime = onRealtimeEvent(async (data) => {
    if (!data || data.type !== "channel_message_received") return;
    try {
      const convs = await listConversations();
      conversations.value = convs || [];
      if (selected.value) {
        const current = conversations.value.find(
          (c) => Number(c.id) === Number(selected.value.id)
        );
        if (current) {
          selected.value = { ...selected.value, ...current };
        }
        if (Number(data.conversation_id) === Number(selected.value.id)) {
          await loadMessages(selected.value.id, { autoScroll: true });
          await markConversationRead(selected.value.id).catch(() => {});
          if (current) current.unread = 0;
          selected.value.unread = 0;
          await unreadStore.refreshChannelsUnread();
        }
      }
    } catch {
      // ignore transient realtime refresh errors
    }
  });
});

onUnmounted(() => {
  if (unsubscribeRealtime) {
    unsubscribeRealtime();
    unsubscribeRealtime = null;
  }
  for (const url of Object.values(mediaCache.value)) {
    if (typeof url === "string" && url.startsWith("blob:")) {
      URL.revokeObjectURL(url);
    }
  }
  mediaCache.value = {};
  mediaInFlight.clear();
});
</script>

<style scoped>
.channels-page {
  padding: 20px 24px;
  max-width: 1320px;
  margin: 0 auto;
}

.page-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  margin-bottom: 16px;
}

.header-left {
  display: flex;
  align-items: center;
  gap: 16px;
}

.back-link {
  color: var(--primary);
  text-decoration: none;
  font-size: 14px;
}

.back-link:hover {
  text-decoration: underline;
}

h1 {
  margin: 0;
  font-size: 20px;
}

.header-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.toolbar-select {
  padding: 7px 10px;
  border: 1px solid var(--border);
  border-radius: 4px;
  background: var(--surface);
  color: var(--text);
  min-width: 190px;
}

.banner {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 14px;
  border-radius: 6px;
  margin-bottom: 12px;
  font-size: 14px;
}

.banner-success {
  background: #e3fcef;
  color: #006644;
  border: 1px solid #abf5d1;
}

.banner-error {
  background: #ffebe6;
  color: #bf2600;
  border: 1px solid #ffbdad;
}

.banner-close {
  margin-left: auto;
  background: transparent;
  border: none;
  color: inherit;
  font-size: 18px;
  line-height: 1;
  padding: 0 4px;
}

.inline-link-btn {
  background: transparent;
  border: none;
  color: var(--primary);
  font-weight: 600;
  text-decoration: underline;
  padding: 0 4px;
}

.chat-layout {
  display: grid;
  grid-template-columns: 320px 1fr;
  height: calc(100vh - 140px);
  min-height: 520px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 8px;
  overflow: hidden;
}

/* Left column */
.chat-sidebar {
  display: flex;
  flex-direction: column;
  border-right: 1px solid var(--border);
  min-height: 0;
  background: var(--surface);
}

.sidebar-search {
  padding: 10px;
  border-bottom: 1px solid var(--border);
}

.search-input {
  width: 100%;
  padding: 7px 10px;
  border: 1px solid var(--border);
  border-radius: 4px;
  background: var(--bg);
  color: var(--text);
}

.search-input:focus {
  outline: none;
  border-color: var(--primary);
  background: var(--surface);
}

.chat-list {
  flex: 1;
  overflow-y: auto;
  min-height: 0;
  padding: 6px;
}

.chat-item {
  display: block;
  width: 100%;
  text-align: left;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 6px;
  padding: 10px 12px;
  margin-bottom: 4px;
  color: var(--text);
  transition: background 0.12s ease;
}

.chat-item:hover {
  background: var(--bg);
}

.chat-item.active {
  background: #deebff;
  border-color: #b3d4ff;
}

.chat-item-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 4px;
}

.chat-item-title {
  font-weight: 600;
  font-size: 14px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.unread-badge {
  flex-shrink: 0;
  background: var(--primary);
  color: #fff;
  font-size: 11px;
  font-weight: 700;
  padding: 1px 7px;
  border-radius: 10px;
}

.chat-item-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 12px;
  color: var(--text-muted);
}

.chat-time {
  flex-shrink: 0;
  font-size: 11px;
}

.chat-item-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 6px;
}

.link-tag {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 3px;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tag-client {
  background: #eae6ff;
  color: #403294;
}

.tag-task {
  background: #e3fcef;
  color: #006644;
}

.provider-pill {
  display: inline-block;
  font-size: 11px;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--bg);
  color: var(--text-muted);
  border: 1px solid var(--border);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 170px;
}

.provider-telegram {
  background: #e6f4ff;
  color: #0052cc;
  border-color: #b3d4ff;
}

.provider-kwork {
  background: #e3fcef;
  color: #006644;
  border-color: #abf5d1;
}

.provider-vk {
  background: #eae6ff;
  color: #403294;
  border-color: #c0b6f2;
}

.provider-max {
  background: #fffae6;
  color: #974f0c;
  border-color: #ffe380;
}

/* Right column */
.chat-main {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  background: var(--surface);
}

.thread-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 18px;
  border-bottom: 1px solid var(--border);
  flex-shrink: 0;
}

.thread-title-block {
  min-width: 0;
}

.thread-title-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.thread-header h2 {
  margin: 0;
  font-size: 16px;
  word-break: break-word;
}

.presence-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 4px;
  font-size: 12px;
  color: var(--text-muted);
}

.btn-link {
  background: transparent;
  border: none;
  color: var(--primary);
  font-size: 12px;
  padding: 0;
  text-decoration: underline;
}

.btn-link:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.presence-err {
  color: var(--danger);
}

.thread-actions {
  display: flex;
  gap: 8px;
  flex-shrink: 0;
}

/* CRM Link Bar */
.crm-link-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 10px 18px;
  background: var(--bg);
  border-bottom: 1px solid var(--border);
  flex-shrink: 0;
}

.link-select {
  padding: 5px 8px;
  border: 1px solid var(--border);
  border-radius: 4px;
  background: var(--surface);
  color: var(--text);
  max-width: 230px;
  font-size: 13px;
}

.btn-sm {
  padding: 5px 10px;
  font-size: 13px;
}

/* Messages */
.chat-messages {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 16px 18px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  background: #fafbfc;
}

.message-bubble {
  max-width: 78%;
  padding: 10px 14px;
  border-radius: 10px;
  overflow-wrap: anywhere;
  border: 1px solid var(--border);
}

.bubble-in {
  align-self: flex-start;
  background: var(--surface);
}

.bubble-out {
  align-self: flex-end;
  background: #deebff;
  border-color: #b3d4ff;
}

.msg-text {
  margin: 0 0 6px;
  white-space: pre-wrap;
  line-height: 1.45;
  font-size: 14px;
}

.msg-text:last-child {
  margin-bottom: 0;
}

.msg-media {
  margin: 4px 0 6px;
}

.media-image-link {
  display: inline-block;
}

.media-image {
  display: block;
  max-width: min(320px, 100%);
  max-height: 260px;
  border-radius: 6px;
  object-fit: contain;
  border: 1px solid var(--border);
  background: var(--surface);
}

.media-file-link,
.media-ext-link {
  color: var(--primary);
  text-decoration: none;
  font-size: 13px;
  font-weight: 500;
}

.media-file-link:hover,
.media-ext-link:hover {
  text-decoration: underline;
}

.media-file-btn {
  background: transparent;
  border: 1px solid var(--border);
  border-radius: 4px;
  padding: 4px 8px;
  color: var(--primary);
  font-size: 13px;
}

.message-meta {
  margin-top: 6px;
  font-size: 11px;
  color: var(--text-muted);
}

.message-error-banner {
  margin-top: 6px;
  padding: 6px 8px;
  border-radius: 4px;
  background: #ffebe6;
  color: #bf2600;
  font-size: 12px;
}

/* Composer */
.chat-composer {
  flex-shrink: 0;
  border-top: 1px solid var(--border);
  padding: 12px 18px;
  background: var(--surface);
}

.composer-hint {
  font-size: 12px;
  color: var(--text-muted);
  margin-bottom: 8px;
}

.composer-row {
  display: flex;
  gap: 10px;
  align-items: flex-end;
}

.composer-input {
  flex: 1;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 4px;
  resize: vertical;
  min-height: 44px;
  max-height: 160px;
  background: var(--surface);
  color: var(--text);
}

.composer-input:focus {
  outline: none;
  border-color: var(--primary);
}

.composer-input:disabled {
  background: var(--bg);
  cursor: not-allowed;
}

.composer-send {
  flex-shrink: 0;
  height: 40px;
}

/* Empty states */
.chat-empty-state {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 32px;
  text-align: center;
  background: #fafbfc;
}

.empty-inner h3 {
  margin: 0 0 8px;
  font-size: 16px;
}

.list-empty {
  padding: 24px 12px;
  text-align: center;
  color: var(--text-muted);
  font-size: 13px;
}

.empty-title {
  margin: 0 0 4px;
  font-weight: 600;
  color: var(--text);
}

.muted {
  color: var(--text-muted);
  margin: 0;
  font-size: 13px;
}

/* Modal */
.overlay {
  position: fixed;
  inset: 0;
  background: rgba(9, 30, 66, 0.54);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 16px;
  z-index: 1000;
}

.modal {
  width: 100%;
  max-width: 520px;
  max-height: 90vh;
  overflow-y: auto;
  background: var(--surface);
  border-radius: 8px;
  padding: 20px;
  box-shadow: 0 8px 24px rgba(9, 30, 66, 0.25);
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.modal-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.modal-header h2 {
  margin: 0;
  font-size: 18px;
}

.close-btn {
  background: transparent;
  border: none;
  font-size: 22px;
  line-height: 1;
  color: var(--text-muted);
  padding: 2px 6px;
}

.mode-toggle {
  display: flex;
  gap: 8px;
}

.mode-btn {
  flex: 1;
  padding: 7px 12px;
  border-radius: 4px;
  border: 1px solid var(--border);
  background: var(--bg);
  color: var(--text);
  font-size: 13px;
  font-weight: 500;
}

.mode-btn.active {
  background: var(--primary);
  border-color: var(--primary);
  color: #fff;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 13px;
  font-weight: 500;
}

.field input,
.field select,
.field textarea {
  padding: 7px 10px;
  border: 1px solid var(--border);
  border-radius: 4px;
  background: var(--surface);
  color: var(--text);
}

.field input:focus,
.field select:focus,
.field textarea:focus {
  outline: none;
  border-color: var(--primary);
}

.modal-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 6px;
}

@media (max-width: 800px) {
  .channels-page {
    padding: 12px;
  }

  .chat-layout {
    grid-template-columns: 1fr;
    height: auto;
    min-height: 0;
  }

  .chat-sidebar {
    border-right: none;
    border-bottom: 1px solid var(--border);
    max-height: 260px;
  }

  .chat-main {
    height: 70vh;
    min-height: 420px;
  }

  .link-select {
    max-width: 100%;
    flex: 1 1 160px;
  }

  .message-bubble {
    max-width: 92%;
  }
}
</style>
