<template>
  <div class="connections-panel">
    <div v-if="notice" class="banner banner-success">
      <span>{{ notice }}</span>
      <button
        type="button"
        class="banner-close"
        aria-label="Закрыть"
        @click="notice = ''"
      >
        ×
      </button>
    </div>

    <div v-if="error" class="banner banner-error">
      <span>{{ error }}</span>
      <button
        type="button"
        class="banner-close"
        aria-label="Закрыть"
        @click="error = ''"
      >
        ×
      </button>
    </div>

    <!-- Kwork Auto-Offer Settings -->
    <section v-if="provider === 'kwork'" class="card kwork-settings-card">
      <div class="card-header-row">
        <h3>Автоотклик Kwork</h3>
      </div>
      <label class="checkbox-row">
        <input
          v-model="kworkAutoOffer"
          type="checkbox"
          :disabled="kworkSettingsBusy"
          @change="handleToggleKworkAutoOffer"
        />
        <span>Автоматически отправлять отклики на релевантные заказы Kwork</span>
      </label>
      <p class="muted">
        При синхронизации новых заказов Kwork система оценит релевантность через ИИ и автоматически поставит отклик в очередь.
      </p>
    </section>

    <!-- Inline Connect / Re-auth Form -->
    <section ref="formSectionRef" class="card connect-form-card">
      <div class="card-header-row">
        <h3>
          {{
            editingConnectionId
              ? `Переавторизация / учётные данные: ${form.label}`
              : `Подключить ${providerTitle}`
          }}
        </h3>
        <button
          v-if="editingConnectionId"
          type="button"
          class="btn secondary btn-sm"
          :disabled="busy"
          @click="resetForm()"
        >
          Отмена
        </button>
      </div>

      <p class="muted">
        {{
          editingConnectionId
            ? "Сессия этого подключения будет обновлена. Существующие диалоги в CRM сохранятся."
            : "Учётные данные шифруются на сервере и не возвращаются в браузер."
        }}
      </p>

      <form class="form-stack" @submit.prevent="handleSubmit">
        <label class="field">
          <span>Название подключения *</span>
          <input
            v-model="form.label"
            type="text"
            maxlength="200"
            required
            :disabled="Boolean(editingConnectionId) || isMidAuthStep"
            :placeholder="providerTitle"
          />
        </label>

        <!-- KWORK -->
        <template v-if="provider === 'kwork'">
          <div class="field-row">
            <label class="field">
              <span>Логин Kwork</span>
              <input
                v-model="form.login"
                type="text"
                autocomplete="username"
                placeholder="email или логин"
              />
            </label>
            <label class="field">
              <span>Пароль Kwork</span>
              <input
                v-model="form.password"
                type="password"
                autocomplete="current-password"
                placeholder="••••••••"
              />
            </label>
          </div>

          <details class="optional-details">
            <summary>Дополнительно: вставить JSON storage_state (необязательно)</summary>
            <label class="field">
              <span>JSON storage_state (Playwright cookies)</span>
              <textarea
                v-model="form.storage_state"
                rows="4"
                placeholder='{"cookies": [...], "origins": [...]}'
              ></textarea>
            </label>
          </details>

          <p class="hint">
            Укажите логин и пароль Kwork (или JSON storage_state). Сессия создаётся автоматически при проверке и синхронизации.
          </p>
        </template>

        <!-- TELEGRAM -->
        <template v-else-if="provider === 'telegram'">
          <p class="hint">
            Используйте API ID и API hash с my.telegram.org. Предпочтительно вход по QR-коду.
          </p>

          <div v-if="telegramStep === 'credentials'" class="mode-switch">
            <button
              type="button"
              class="mode-btn"
              :class="{ active: telegramMode === 'qr' }"
              :disabled="busy"
              @click="switchTelegramMode('qr')"
            >
              QR-код
            </button>
            <button
              type="button"
              class="mode-btn"
              :class="{ active: telegramMode === 'phone' }"
              :disabled="busy"
              @click="switchTelegramMode('phone')"
            >
              Телефон + код
            </button>
          </div>

          <div class="field-row">
            <label class="field">
              <span>API ID *</span>
              <input
                v-model="form.api_id"
                type="text"
                inputmode="numeric"
                :required="telegramStep === 'credentials'"
                :disabled="telegramStep !== 'credentials'"
                placeholder="12345678"
              />
            </label>
            <label class="field">
              <span>API hash *</span>
              <input
                v-model="form.api_hash"
                type="password"
                autocomplete="off"
                :required="telegramStep === 'credentials'"
                :disabled="telegramStep !== 'credentials'"
                placeholder="32-символьный ключ"
              />
            </label>
          </div>

          <label
            v-if="telegramMode === 'phone' && telegramStep !== 'qr'"
            class="field"
          >
            <span>Телефон *</span>
            <input
              v-model="form.phone"
              type="tel"
              autocomplete="tel"
              placeholder="+79991234567"
              :required="telegramStep === 'credentials'"
              :disabled="telegramStep !== 'credentials'"
            />
          </label>

          <div v-if="telegramStep === 'qr'" class="qr-box">
            <div class="qr-frame">
              <img
                v-if="telegramQrSvg"
                :src="svgToDataUrl(telegramQrSvg)"
                alt="Telegram QR-код"
                class="qr-img"
              />
              <span v-else class="muted">Генерация QR…</span>
            </div>
            <p class="hint">
              Telegram → Настройки → Устройства → Подключить устройство. Статус проверяется автоматически каждые 2.5 сек.
            </p>
          </div>

          <label v-if="telegramStep === 'code'" class="field">
            <span>Код из Telegram *</span>
            <input
              v-model="form.code"
              type="text"
              inputmode="numeric"
              autocomplete="one-time-code"
              maxlength="20"
              placeholder="12345"
              required
            />
          </label>

          <label
            v-if="telegramStep === 'code' || telegramStep === 'password'"
            class="field"
          >
            <span>
              {{
                telegramStep === "password"
                  ? "Пароль 2FA Telegram *"
                  : "Пароль 2FA (если включён)"
              }}
            </span>
            <input
              v-model="form.password"
              type="password"
              autocomplete="current-password"
              :required="telegramStep === 'password'"
              placeholder="Облачный пароль"
            />
          </label>
        </template>

        <!-- MAX -->
        <template v-else-if="provider === 'max'">
          <div v-if="maxStep !== 'code' && maxStep !== 'password'" class="mode-switch">
            <button
              type="button"
              class="mode-btn"
              :class="{ active: maxMode === 'qr' }"
              :disabled="busy"
              @click="switchMaxMode('qr')"
            >
              QR-код
            </button>
            <button
              type="button"
              class="mode-btn"
              :class="{ active: maxMode === 'token' }"
              :disabled="busy"
              @click="switchMaxMode('token')"
            >
              Токен
            </button>
            <button
              type="button"
              class="mode-btn"
              :class="{ active: maxMode === 'phone' }"
              :disabled="busy"
              @click="switchMaxMode('phone')"
            >
              Телефон
            </button>
          </div>

          <!-- MAX QR -->
          <template v-if="maxMode === 'qr'">
            <div v-if="maxStep === 'qr' && (maxQrSvg || maxQrPng)" class="qr-box">
              <div class="qr-frame">
                <img
                  v-if="maxQrSvg"
                  :src="svgToDataUrl(maxQrSvg)"
                  alt="MAX QR-код"
                  class="qr-img"
                />
                <img
                  v-else-if="maxQrPng"
                  :src="normalizePngSrc(maxQrPng)"
                  alt="MAX QR-код"
                  class="qr-img"
                />
              </div>
              <p class="hint">
                {{ maxHint || "Отсканируйте QR в приложении MAX: Настройки → Устройства / вход с другого устройства." }}
              </p>
            </div>

            <label v-else-if="maxStep === 'password'" class="field">
              <span>Пароль 2FA аккаунта MAX *</span>
              <input
                v-model="form.password"
                type="password"
                autocomplete="current-password"
                required
                placeholder="Пароль двухфакторной защиты MAX"
              />
            </label>

            <p v-else class="hint">
              Нажмите «Показать QR», затем отсканируйте код в приложении MAX на телефоне.
            </p>
          </template>

          <!-- MAX Token -->
          <template v-else-if="maxMode === 'token'">
            <label class="field">
              <span>Токен или JSON сессии MAX *</span>
              <textarea
                v-model="form.token"
                rows="4"
                required
                placeholder="Вставьте токен или JSON сессии MAX"
              ></textarea>
            </label>
            <label class="field">
              <span>Телефон (необязательно)</span>
              <input
                v-model="form.phone"
                type="tel"
                placeholder="+79991234567"
              />
            </label>
          </template>

          <!-- MAX Phone -->
          <template v-else-if="maxMode === 'phone'">
            <label class="field">
              <span>Телефон MAX *</span>
              <input
                v-model="form.phone"
                type="tel"
                autocomplete="tel"
                placeholder="+79991234567"
                :required="maxStep !== 'code'"
                :disabled="maxStep === 'code'"
              />
            </label>

            <template v-if="maxStep === 'code'">
              <label class="field">
                <span>Код подтверждения MAX *</span>
                <input
                  v-model="form.code"
                  type="text"
                  inputmode="numeric"
                  autocomplete="one-time-code"
                  maxlength="20"
                  required
                  placeholder="Код из SMS или приложения MAX"
                />
              </label>
              <p v-if="maxHint" class="hint">{{ maxHint }}</p>
            </template>
          </template>
        </template>

        <!-- VK -->
        <template v-else-if="provider === 'vk'">
          <div v-if="vkStep !== 'code'" class="mode-switch">
            <button
              type="button"
              class="mode-btn"
              :class="{ active: vkMode === 'qr' }"
              :disabled="busy"
              @click="switchVkMode('qr')"
            >
              QR-код
            </button>
            <button
              type="button"
              class="mode-btn"
              :class="{ active: vkMode === 'token' }"
              :disabled="busy"
              @click="switchVkMode('token')"
            >
              Токен
            </button>
          </div>

          <!-- VK QR -->
          <template v-if="vkMode === 'qr'">
            <div v-if="vkQrSvg || vkQrPng" class="qr-box">
              <div class="qr-frame">
                <img
                  v-if="vkQrSvg"
                  :src="svgToDataUrl(vkQrSvg)"
                  alt="VK QR-код"
                  class="qr-img"
                />
                <img
                  v-else-if="vkQrPng"
                  :src="normalizePngSrc(vkQrPng)"
                  alt="VK QR-код"
                  class="qr-img"
                />
              </div>
              <p class="hint">
                {{
                  vkHint ||
                  "Отсканируйте QR в приложении VK (камера / «Вход через QR») и подтвердите вход."
                }}
              </p>
            </div>

            <template v-if="vkQrSvg || vkQrPng || vkStep === 'code'">
              <label class="field">
                <span>
                  {{
                    vkStep === "code"
                      ? "Код подтверждения VK с телефона *"
                      : "Код подтверждения (если VK запросит)"
                  }}
                </span>
                <input
                  v-model="form.code"
                  type="text"
                  inputmode="numeric"
                  autocomplete="one-time-code"
                  maxlength="12"
                  placeholder="Введите цифры с экрана телефона"
                  :required="vkStep === 'code'"
                />
              </label>
              <p v-if="vkStep === 'code'" class="hint">
                Автоопрос приостановлен. Введите код и нажмите «Отправить код».
              </p>
            </template>
            <p v-else class="hint">
              Нажмите «Показать QR» и отсканируйте код в приложении VK на телефоне.
            </p>
          </template>

          <!-- VK Token -->
          <template v-else-if="vkMode === 'token'">
            <label class="field">
              <span>Пользовательский access_token VK или OAuth URL *</span>
              <textarea
                v-model="form.token"
                rows="4"
                required
                placeholder="access_token… или https://oauth.vk.com/blank.html#access_token=…"
              ></textarea>
            </label>
          </template>
        </template>

        <!-- FL / WORKSPACE -->
        <template v-else-if="provider === 'fl' || provider === 'workspace'">
          <p class="hint">
            Внешний импорт: создайте запись подключения, чтобы принимать заказы и диалоги через внешний сборщик или RSS-источники.
          </p>
        </template>

        <div class="form-actions">
          <button type="submit" class="btn" :disabled="busy">
            {{ busy ? "Выполнение…" : submitButtonLabel }}
          </button>

          <button
            v-if="provider === 'max' && maxMode === 'phone' && maxStep === 'code'"
            type="button"
            class="btn secondary"
            :disabled="busy || !maxResendReady"
            @click="handleMaxResendCode"
          >
            {{ maxResendReady ? "Отправить код повторно" : "Повтор через минуту…" }}
          </button>

          <button
            v-if="isMidAuthStep"
            type="button"
            class="btn secondary"
            :disabled="busy"
            @click="resetAuthSteps"
          >
            Начать заново
          </button>
        </div>
      </form>
    </section>

    <!-- Existing Connections Grid -->
    <section class="connections-section">
      <div class="section-head">
        <h3>Подключения ({{ providerConnections.length }})</h3>
        <button
          type="button"
          class="btn secondary btn-sm"
          :disabled="loading"
          @click="loadConnections"
        >
          {{ loading ? "Обновление…" : "Обновить" }}
        </button>
      </div>

      <div v-if="loading && providerConnections.length === 0" class="empty-card">
        Загрузка подключений…
      </div>

      <div v-else-if="providerConnections.length === 0" class="empty-card">
        Подключений для {{ providerTitle }} пока нет. Используйте форму выше, чтобы добавить первое подключение.
      </div>

      <div v-else class="connections-grid">
        <article
          v-for="item in providerConnections"
          :key="item.id"
          class="card conn-card"
        >
          <div class="conn-card-top">
            <span class="conn-avatar">
              {{ (item.provider || "?").slice(0, 2).toUpperCase() }}
            </span>
            <span class="status-pill" :class="statusMeta(item).cls">
              {{ statusMeta(item).label }}
            </span>
          </div>

          <h4 class="conn-title">{{ item.label }}</h4>
          <p class="conn-identity">
            {{ item.identity || "Профиль ещё не подтверждён" }}
          </p>

          <div class="cap-chips">
            <span v-if="item.capabilities?.orders" class="chip">Заказы</span>
            <span v-if="item.capabilities?.dialogs" class="chip">Диалоги</span>
            <span v-if="item.capabilities?.send" class="chip">Отправка</span>
            <span
              v-if="!item.capabilities?.orders && !item.capabilities?.dialogs"
              class="chip chip-muted"
            >
              Внешний импорт
            </span>
          </div>

          <p class="conn-sync">
            Последняя синхронизация:
            {{ item.last_sync_at ? formatDate(item.last_sync_at) : "не выполнялась" }}
          </p>

          <div v-if="item.last_error" class="conn-error-banner">
            {{ item.last_error }}
          </div>

          <div class="conn-actions">
            <button
              v-if="item.provider !== 'fl' && item.provider !== 'workspace'"
              type="button"
              class="btn secondary btn-sm"
              :disabled="busy"
              @click="startReauth(item)"
            >
              {{ needsReauth(item) ? "Переавторизовать" : "Учётные данные" }}
            </button>

            <button
              v-if="item.configured"
              type="button"
              class="btn secondary btn-sm"
              :disabled="busy || !item.enabled"
              @click="handleCheck(item)"
            >
              Проверить
            </button>

            <button
              v-if="item.configured"
              type="button"
              class="btn btn-sm"
              :disabled="busy || !item.enabled"
              @click="handleSync(item)"
            >
              Синхронизировать
            </button>

            <button
              type="button"
              class="btn secondary btn-sm"
              :disabled="busy"
              @click="handleToggleEnabled(item)"
            >
              {{ item.enabled ? "Пауза" : "Включить" }}
            </button>

            <button
              v-if="item.configured"
              type="button"
              class="btn danger-outline btn-sm"
              :disabled="busy"
              @click="handleRevoke(item)"
            >
              Сбросить сессию
            </button>

            <button
              type="button"
              class="btn danger-outline btn-sm"
              :disabled="busy"
              @click="handleDelete(item)"
            >
              Удалить
            </button>
          </div>
        </article>
      </div>
    </section>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { getKworkSettings, saveKworkSettings } from "../api/orders";
import {
  checkConnection,
  createConnection,
  deleteConnection,
  listConnections,
  maxQrPoll,
  maxQrStart,
  maxSendCode,
  maxSignIn,
  maxTokenLogin,
  revokeConnectionCredentials,
  saveConnectionCredentials,
  syncConnection,
  telegramQrPoll,
  telegramQrStart,
  telegramSendCode,
  telegramSignIn,
  updateConnection,
  vkQrPoll,
  vkQrStart,
  vkTokenLogin,
} from "../api/channels";

const props = defineProps({
  provider: {
    type: String,
    required: true,
    validator: (v) =>
      ["kwork", "telegram", "max", "vk", "fl", "workspace"].includes(v),
  },
});

const PROVIDER_TITLES = {
  kwork: "Kwork",
  telegram: "Telegram",
  max: "MAX",
  vk: "ВКонтакте",
  fl: "FL.ru",
  workspace: "Workspace",
};

const POLL_INTERVAL_MS = 2500;

const formSectionRef = ref(null);
const connections = ref([]);
const loading = ref(false);
const busy = ref(false);
const error = ref("");
const notice = ref("");

// Kwork settings
const kworkAutoOffer = ref(false);
const kworkSettingsBusy = ref(false);

// Editing / Re-auth state
const editingConnectionId = ref(null);
const form = ref(createEmptyForm(props.provider));

// Telegram auth state
const telegramMode = ref("qr"); // 'qr' | 'phone'
const telegramStep = ref("credentials"); // 'credentials' | 'qr' | 'code' | 'password'
const telegramQrSvg = ref("");
let telegramQrTimer = null;
let telegramPollInFlight = false;

// MAX auth state
const maxMode = ref("qr"); // 'qr' | 'token' | 'phone'
const maxStep = ref("qr"); // 'qr' | 'token' | 'phone' | 'code' | 'password'
const maxQrSvg = ref("");
const maxQrPng = ref("");
const maxHint = ref("");
const maxResendReady = ref(true);
let maxQrTimer = null;
let maxResendTimer = null;
let maxPollInFlight = false;

// VK auth state
const vkMode = ref("qr"); // 'qr' | 'token'
const vkStep = ref("qr"); // 'qr' | 'code' | 'token'
const vkQrSvg = ref("");
const vkQrPng = ref("");
const vkHint = ref("");
let vkQrTimer = null;
let vkPollInFlight = false;

const providerTitle = computed(
  () => PROVIDER_TITLES[props.provider] || props.provider
);

const providerConnections = computed(() =>
  connections.value.filter((c) => c.provider === props.provider)
);

const isMidAuthStep = computed(() => {
  if (props.provider === "telegram") {
    return telegramStep.value !== "credentials";
  }
  if (props.provider === "max") {
    if (maxMode.value === "qr") {
      return Boolean(maxQrSvg.value || maxQrPng.value || maxStep.value === "password");
    }
    if (maxMode.value === "phone") {
      return maxStep.value === "code";
    }
  }
  if (props.provider === "vk" && vkMode.value === "qr") {
    return Boolean(vkQrSvg.value || vkQrPng.value || vkStep.value === "code");
  }
  return false;
});

const submitButtonLabel = computed(() => {
  if (props.provider === "telegram") {
    if (telegramStep.value === "credentials") {
      return telegramMode.value === "qr" ? "Показать QR" : "Отправить код";
    }
    if (telegramStep.value === "qr") return "Проверить вход";
    if (telegramStep.value === "password") return "Подтвердить 2FA";
    return "Войти";
  }
  if (props.provider === "max") {
    if (maxMode.value === "qr") {
      if (maxStep.value === "password") return "Подтвердить 2FA";
      return maxQrSvg.value || maxQrPng.value ? "Проверить вход" : "Показать QR";
    }
    if (maxMode.value === "token") return "Войти по токену";
    return maxStep.value === "code" ? "Войти" : "Отправить код";
  }
  if (props.provider === "vk") {
    if (vkMode.value === "qr") {
      const hasDigits = String(form.value.code || "").replace(/\D/g, "").length >= 4;
      if (vkStep.value === "code" || hasDigits) return "Отправить код";
      return vkQrSvg.value || vkQrPng.value ? "Проверить вход" : "Показать QR";
    }
    return "Войти по токену";
  }
  if (props.provider === "fl" || props.provider === "workspace") {
    return "Создать подключение";
  }
  return editingConnectionId.value ? "Сохранить учётные данные" : "Подключить";
});

function createEmptyForm(providerName, labelOverride = "") {
  return {
    label: labelOverride || PROVIDER_TITLES[providerName] || providerName || "",
    login: "",
    password: "",
    storage_state: "",
    api_id: "",
    api_hash: "",
    phone: "",
    code: "",
    token: "",
  };
}

function extractError(err, fallback = "Произошла ошибка") {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail) && detail.length > 0) {
    return detail.map((d) => d?.msg || String(d)).join("; ");
  }
  return err?.message || fallback;
}

function formatDate(value) {
  if (!value) return "";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  return d.toLocaleString("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function svgToDataUrl(svg) {
  if (!svg) return "";
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
}

function normalizePngSrc(raw) {
  if (!raw) return "";
  if (raw.startsWith("data:") || raw.startsWith("http://") || raw.startsWith("https://")) {
    return raw;
  }
  return `data:image/png;base64,${raw}`;
}

function normalizePhone(raw) {
  const trimmed = String(raw || "").trim();
  const digits = trimmed.replace(/\D/g, "");
  if (digits.length === 11 && digits.startsWith("7")) return `+${digits}`;
  if (digits.length === 10) return `+7${digits}`;
  if (trimmed.startsWith("+") && digits.length >= 10) return `+${digits}`;
  return trimmed;
}

function needsReauth(item) {
  return (
    ["needs_login", "error", "unverified"].includes(String(item?.status || "")) ||
    Boolean(item?.last_error)
  );
}

function statusMeta(item) {
  if (!item.enabled) {
    return { label: "Приостановлено", cls: "pill-disabled" };
  }
  switch (item.status) {
    case "ready":
    case "connected":
      return { label: "Подключено", cls: "pill-connected" };
    case "error":
      return { label: "Ошибка", cls: "pill-error" };
    case "needs_login":
      return { label: "Требуется вход", cls: "pill-needs-login" };
    case "unverified":
      return { label: "Не проверено", cls: "pill-needs-login" };
    case "external_only":
      return { label: "Внешний импорт", cls: "pill-disabled" };
    default:
      return { label: item.status || "Неизвестно", cls: "pill-disabled" };
  }
}

// --- Timer management ---

function stopTelegramQrPoll() {
  if (telegramQrTimer !== null) {
    clearInterval(telegramQrTimer);
    telegramQrTimer = null;
  }
  telegramPollInFlight = false;
}

function stopMaxQrPoll() {
  if (maxQrTimer !== null) {
    clearInterval(maxQrTimer);
    maxQrTimer = null;
  }
  maxPollInFlight = false;
}

function stopMaxResendTimer() {
  if (maxResendTimer !== null) {
    clearTimeout(maxResendTimer);
    maxResendTimer = null;
  }
}

function stopVkQrPoll() {
  if (vkQrTimer !== null) {
    clearInterval(vkQrTimer);
    vkQrTimer = null;
  }
  vkPollInFlight = false;
}

function stopAllTimers() {
  stopTelegramQrPoll();
  stopMaxQrPoll();
  stopMaxResendTimer();
  stopVkQrPoll();
}

function resetAuthSteps() {
  stopAllTimers();
  telegramStep.value = "credentials";
  telegramQrSvg.value = "";
  maxStep.value = maxMode.value;
  maxQrSvg.value = "";
  maxQrPng.value = "";
  maxHint.value = "";
  maxResendReady.value = true;
  vkStep.value = vkMode.value;
  vkQrSvg.value = "";
  vkQrPng.value = "";
  vkHint.value = "";
  form.value.code = "";
  form.value.password = "";
}

function resetForm(existingItem = null) {
  stopAllTimers();
  editingConnectionId.value = existingItem?.id ?? null;
  telegramMode.value = "qr";
  telegramStep.value = "credentials";
  telegramQrSvg.value = "";
  maxMode.value = "qr";
  maxStep.value = "qr";
  maxQrSvg.value = "";
  maxQrPng.value = "";
  maxHint.value = "";
  maxResendReady.value = true;
  vkMode.value = "qr";
  vkStep.value = "qr";
  vkQrSvg.value = "";
  vkQrPng.value = "";
  vkHint.value = "";
  form.value = createEmptyForm(props.provider, existingItem?.label || "");
}

function switchTelegramMode(mode) {
  stopTelegramQrPoll();
  telegramMode.value = mode;
  telegramStep.value = "credentials";
  telegramQrSvg.value = "";
  form.value.code = "";
  form.value.password = "";
  error.value = "";
}

function switchMaxMode(mode) {
  stopMaxQrPoll();
  stopMaxResendTimer();
  maxMode.value = mode;
  maxStep.value = mode;
  maxQrSvg.value = "";
  maxQrPng.value = "";
  maxHint.value = "";
  maxResendReady.value = true;
  form.value.code = "";
  form.value.password = "";
  error.value = "";
}

function switchVkMode(mode) {
  stopVkQrPoll();
  vkMode.value = mode;
  vkStep.value = mode;
  vkQrSvg.value = "";
  vkQrPng.value = "";
  vkHint.value = "";
  form.value.code = "";
  error.value = "";
}

function startReauth(item) {
  resetForm(item);
  error.value = "";
  notice.value = `Режим обновления учётных данных для «${item.label}».`;
  formSectionRef.value?.scrollIntoView({ behavior: "smooth", block: "start" });
}

// --- Data loading ---

async function loadConnections() {
  loading.value = true;
  try {
    connections.value = (await listConnections()) || [];
  } catch (err) {
    error.value = extractError(err, "Не удалось загрузить подключения");
  } finally {
    loading.value = false;
  }
}

async function loadKworkSettings() {
  if (props.provider !== "kwork") return;
  kworkSettingsBusy.value = true;
  try {
    const res = await getKworkSettings();
    kworkAutoOffer.value = Boolean(res?.auto_offer);
  } catch {
    // ignore if settings unavailable
  } finally {
    kworkSettingsBusy.value = false;
  }
}

async function handleToggleKworkAutoOffer() {
  const nextVal = Boolean(kworkAutoOffer.value);
  kworkSettingsBusy.value = true;
  error.value = "";
  notice.value = "";
  try {
    const res = await saveKworkSettings({ auto_offer: nextVal });
    kworkAutoOffer.value = Boolean(res?.auto_offer);
    notice.value = kworkAutoOffer.value
      ? "Автоотклик Kwork включён."
      : "Автоотклик Kwork выключен.";
  } catch (err) {
    kworkAutoOffer.value = !nextVal;
    error.value = extractError(err, "Не удалось сохранить настройки Kwork");
  } finally {
    kworkSettingsBusy.value = false;
  }
}

async function ensureConnectionId() {
  if (editingConnectionId.value) return editingConnectionId.value;
  const label = (form.value.label || providerTitle.value).trim();
  const created = await createConnection({
    provider: props.provider,
    label,
  });
  editingConnectionId.value = created.id;
  await loadConnections();
  return created.id;
}

// --- Telegram flows ---

async function startTelegramQr() {
  const apiId = String(form.value.api_id || "").trim();
  const apiHash = String(form.value.api_hash || "").trim();
  if (!apiId || !apiHash) {
    throw new Error("Укажите API ID и API hash.");
  }
  stopTelegramQrPoll();
  const id = await ensureConnectionId();
  const res = await telegramQrStart(id, { api_id: apiId, api_hash: apiHash });
  telegramStep.value = "qr";
  telegramQrSvg.value = res.qr_svg || "";
  notice.value =
    "Отсканируйте QR в Telegram: Настройки → Устройства → Подключить устройство.";
  await loadConnections();

  telegramQrTimer = setInterval(() => {
    if (telegramPollInFlight || telegramStep.value !== "qr") return;
    void pollTelegramQrOnce().catch((err) => {
      error.value = extractError(err, "Ошибка проверки QR Telegram");
      stopTelegramQrPoll();
    });
  }, POLL_INTERVAL_MS);
}

async function pollTelegramQrOnce(withPassword = false) {
  const id = editingConnectionId.value;
  if (!id) throw new Error("Сначала начните QR-вход.");
  if (telegramPollInFlight) return;
  telegramPollInFlight = true;
  try {
    const payload = withPassword ? { password: form.value.password } : {};
    const res = await telegramQrPoll(id, payload);
    if (
      res.needs_password ||
      res.status === "needs_password" ||
      res.status === "password_required"
    ) {
      stopTelegramQrPoll();
      telegramStep.value = "password";
      notice.value = "Аккаунт защищён 2FA. Введите облачный пароль Telegram.";
      return;
    }
    if (res.status === "pending") {
      if (res.qr_svg) telegramQrSvg.value = res.qr_svg;
      return;
    }
    stopTelegramQrPoll();
    notice.value = res.identity
      ? `Telegram подключён как ${res.identity}. Нажмите «Проверить».`
      : "Telegram подключён. Нажмите «Проверить».";
    resetForm();
    await loadConnections();
  } finally {
    telegramPollInFlight = false;
  }
}

async function sendTelegramCode() {
  const apiId = String(form.value.api_id || "").trim();
  const apiHash = String(form.value.api_hash || "").trim();
  const phone = normalizePhone(form.value.phone);
  if (!apiId || !apiHash || !phone) {
    throw new Error("Укажите API ID, API hash и телефон.");
  }
  const id = await ensureConnectionId();
  const res = await telegramSendCode(id, {
    api_id: apiId,
    api_hash: apiHash,
    phone,
  });
  telegramStep.value = "code";
  form.value.code = "";
  form.value.password = "";
  notice.value = `Код отправлен в приложение Telegram на ${res.phone || phone}.`;
  await loadConnections();
}

async function signInTelegram() {
  const id = editingConnectionId.value;
  if (!id) throw new Error("Сначала запросите код.");
  if (telegramStep.value === "password") {
    if (!form.value.password) throw new Error("Введите пароль 2FA.");
    if (telegramMode.value === "qr") {
      await pollTelegramQrOnce(true);
      return;
    }
    const res = await telegramSignIn(id, { password: form.value.password });
    if (res.needs_password) {
      notice.value = "Неверный пароль 2FA. Попробуйте ещё раз.";
      return;
    }
    notice.value = res.identity
      ? `Telegram подключён как ${res.identity}. Нажмите «Проверить».`
      : "Telegram подключён. Нажмите «Проверить».";
    resetForm();
    await loadConnections();
    return;
  }

  const code = String(form.value.code || "").trim();
  if (!code) throw new Error("Введите код из Telegram.");
  const payload = {
    code,
    password: form.value.password || undefined,
  };
  const res = await telegramSignIn(id, payload);
  if (res.needs_password) {
    telegramStep.value = "password";
    notice.value = "Аккаунт защищён 2FA. Введите облачный пароль Telegram.";
    return;
  }
  notice.value = res.identity
    ? `Telegram подключён как ${res.identity}. Нажмите «Проверить».`
    : "Telegram подключён. Нажмите «Проверить».";
  resetForm();
  await loadConnections();
}

// --- MAX flows ---

async function startMaxQr() {
  stopMaxQrPoll();
  const id = await ensureConnectionId();
  const res = await maxQrStart(id);
  maxStep.value = "qr";
  maxQrSvg.value = res.qr_svg || "";
  maxQrPng.value = res.qr_png || "";
  maxHint.value = res.hint || "";
  notice.value =
    "Отсканируйте QR в MAX: Настройки → Устройства / вход с другого устройства.";
  await loadConnections();

  maxQrTimer = setInterval(() => {
    if (maxPollInFlight || maxStep.value !== "qr") return;
    void pollMaxQrOnce().catch((err) => {
      error.value = extractError(err, "Ошибка проверки QR MAX");
      stopMaxQrPoll();
    });
  }, POLL_INTERVAL_MS);
}

async function pollMaxQrOnce(withPassword = false) {
  const id = editingConnectionId.value;
  if (!id) throw new Error("Сначала покажите QR.");
  if (maxPollInFlight) return;
  maxPollInFlight = true;
  try {
    const payload = withPassword ? { password: form.value.password } : {};
    const res = await maxQrPoll(id, payload);
    if (
      res.needs_password ||
      res.status === "needs_password" ||
      res.status === "password_required"
    ) {
      stopMaxQrPoll();
      maxStep.value = "password";
      if (res.hint) maxHint.value = res.hint;
      notice.value = "Аккаунт MAX защищён 2FA. Введите пароль аккаунта MAX.";
      return;
    }
    if (res.status === "pending") {
      if (res.qr_svg) maxQrSvg.value = res.qr_svg;
      if (res.qr_png) maxQrPng.value = res.qr_png;
      return;
    }
    stopMaxQrPoll();
    notice.value = res.identity
      ? `MAX подключён как ${res.identity}. Нажмите «Проверить».`
      : "MAX подключён. Нажмите «Проверить».";
    resetForm();
    await loadConnections();
  } finally {
    maxPollInFlight = false;
  }
}

function armMaxResendCooldown(ms) {
  maxResendReady.value = false;
  stopMaxResendTimer();
  maxResendTimer = setTimeout(() => {
    maxResendReady.value = true;
    maxResendTimer = null;
  }, Math.max(1000, ms || 60000));
}

async function sendMaxCode(resend = false) {
  const id = resend ? editingConnectionId.value : await ensureConnectionId();
  if (!id) throw new Error("Сначала запросите код.");
  let payload;
  if (resend) {
    payload = { resend: true };
  } else {
    const phone = normalizePhone(form.value.phone);
    if (!phone) throw new Error("Укажите телефон MAX.");
    payload = { phone };
  }
  const res = await maxSendCode(id, payload);
  maxStep.value = "code";
  form.value.code = "";
  maxHint.value =
    res.hint || "Код приходит в SMS или пушем в приложение MAX на этом номере.";
  armMaxResendCooldown(res.retry_after_ms || 60000);
  notice.value = resend
    ? `Код запрошен повторно для ${res.phone || form.value.phone}.`
    : `Код отправлен для ${res.phone || form.value.phone}.`;
  await loadConnections();
}

async function handleMaxResendCode() {
  busy.value = true;
  error.value = "";
  try {
    await sendMaxCode(true);
  } catch (err) {
    error.value = extractError(err, "Не удалось повторно отправить код MAX");
  } finally {
    busy.value = false;
  }
}

async function signInMaxPhone() {
  const id = editingConnectionId.value;
  if (!id) throw new Error("Сначала запросите код.");
  const code = String(form.value.code || "").trim();
  if (!code) throw new Error("Введите код подтверждения MAX.");
  const res = await maxSignIn(id, { code });
  stopMaxResendTimer();
  notice.value = res.identity
    ? `MAX подключён как ${res.identity}. Нажмите «Проверить».`
    : "MAX подключён. Нажмите «Проверить».";
  resetForm();
  await loadConnections();
}

async function loginMaxToken() {
  const tokenVal = String(form.value.token || "").trim();
  if (tokenVal.length < 20) {
    throw new Error("Вставьте токен или JSON сессии MAX (не менее 20 символов).");
  }
  const id = await ensureConnectionId();
  const phone = form.value.phone ? normalizePhone(form.value.phone) : null;
  const res = await maxTokenLogin(id, { token: tokenVal, phone });
  notice.value = res.identity
    ? `MAX подключён как ${res.identity}. Нажмите «Проверить».`
    : "MAX подключён по токену. Нажмите «Проверить».";
  resetForm();
  await loadConnections();
}

// --- VK flows ---

function startVkQrPollingLoop() {
  stopVkQrPoll();
  vkQrTimer = setInterval(() => {
    if (vkPollInFlight) return;
    // Pause auto-polling when backend requires a confirmation code or user is typing a code
    if (vkStep.value === "code") return;
    if (String(form.value.code || "").trim()) return;
    void pollVkQrOnce({ submitCode: false }).catch((err) => {
      error.value = extractError(err, "Ошибка проверки QR VK");
      stopVkQrPoll();
    });
  }, POLL_INTERVAL_MS);
}

async function startVkQr() {
  stopVkQrPoll();
  const id = await ensureConnectionId();
  const res = await vkQrStart(id);
  vkQrSvg.value = res.qr_svg || "";
  vkQrPng.value = res.qr_png || "";
  vkHint.value = res.hint || "";
  if (res.needs_code || res.status === "needs_code") {
    vkStep.value = "code";
    notice.value = "Введите код подтверждения с телефона и нажмите «Отправить код».";
  } else {
    vkStep.value = "qr";
    notice.value = "Отсканируйте QR в приложении VK и подтвердите вход.";
    startVkQrPollingLoop();
  }
  await loadConnections();
}

async function pollVkQrOnce({ submitCode = false } = {}) {
  const id = editingConnectionId.value;
  if (!id) throw new Error("Сначала покажите QR.");
  if (vkPollInFlight) return;
  vkPollInFlight = true;
  try {
    const payload = {};
    if (submitCode) {
      const digits = String(form.value.code || "").replace(/\D/g, "");
      if (digits.length < 4) {
        throw new Error("Введите код подтверждения с телефона (4–8 цифр).");
      }
      payload.code = digits;
    }
    const res = await vkQrPoll(id, payload);
    if (res.qr_svg) vkQrSvg.value = res.qr_svg;
    if (res.qr_png) vkQrPng.value = res.qr_png;
    if (res.hint) vkHint.value = res.hint;

    if (res.status === "ready") {
      stopVkQrPoll();
      notice.value = res.identity
        ? `VK подключён: ${res.identity}. Нажмите «Проверить».`
        : "VK подключён. Нажмите «Проверить».";
      resetForm();
      await loadConnections();
      return;
    }

    if (res.needs_code || res.status === "needs_code") {
      // Pause auto-polling while user enters confirmation code
      stopVkQrPoll();
      vkStep.value = "code";
      notice.value =
        "VK запросил код подтверждения с телефона. Введите код и нажмите «Отправить код».";
      return;
    }

    if (submitCode) {
      form.value.code = "";
      vkStep.value = "qr";
      notice.value = "Код отправлен, ожидаем подтверждение входа VK…";
      startVkQrPollingLoop();
      return;
    }

    if (res.awaiting_confirm || res.status === "awaiting_confirm") {
      notice.value =
        "Подтвердите вход в приложении VK. Если на телефоне показан код — введите его ниже.";
    }
  } finally {
    vkPollInFlight = false;
  }
}

async function loginVkToken() {
  const tokenVal = String(form.value.token || "").trim();
  if (tokenVal.length < 20) {
    throw new Error("Вставьте access_token VK или OAuth URL (не менее 20 символов).");
  }
  const id = await ensureConnectionId();
  const res = await vkTokenLogin(id, { token: tokenVal });
  notice.value = res.identity
    ? `VK подключён: ${res.identity}. Нажмите «Проверить».`
    : "VK токен сохранён. Нажмите «Проверить».";
  resetForm();
  await loadConnections();
}

// --- Kwork & External flows ---

async function submitKworkCredentials() {
  const login = String(form.value.login || "").trim();
  const password = String(form.value.password || "");
  const rawState = String(form.value.storage_state || "").trim();

  const data = {};
  if (login || password) {
    if (!login || !password) {
      throw new Error("Укажите и логин, и пароль Kwork.");
    }
    data.login = login;
    data.password = password;
  }
  if (rawState) {
    let parsed;
    try {
      parsed = JSON.parse(rawState);
    } catch {
      throw new Error("Некорректный JSON в поле storage_state.");
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new Error("storage_state должен быть JSON-объектом.");
    }
    data.storage_state = parsed;
  }
  if (!data.login && !data.storage_state) {
    throw new Error("Укажите логин и пароль Kwork или вставьте JSON storage_state.");
  }

  const id = await ensureConnectionId();
  await saveConnectionCredentials(id, data);
  notice.value =
    "Учётные данные Kwork сохранены. Нажмите «Проверить» для создания и проверки сессии.";
  resetForm();
  await loadConnections();
}

async function submitExternalConnection() {
  const label = (form.value.label || providerTitle.value).trim();
  if (!label) throw new Error("Укажите название подключения.");
  await createConnection({ provider: props.provider, label });
  notice.value = "Подключение для внешнего импорта создано.";
  resetForm();
  await loadConnections();
}

// --- Main form submit dispatcher ---

async function handleSubmit() {
  busy.value = true;
  error.value = "";
  notice.value = "";
  try {
    if (props.provider === "kwork") {
      await submitKworkCredentials();
    } else if (props.provider === "telegram") {
      if (telegramStep.value === "credentials") {
        if (telegramMode.value === "qr") {
          await startTelegramQr();
        } else {
          await sendTelegramCode();
        }
      } else if (telegramStep.value === "qr") {
        await pollTelegramQrOnce(false);
      } else {
        await signInTelegram();
      }
    } else if (props.provider === "max") {
      if (maxMode.value === "qr") {
        if (maxStep.value === "password") {
          await pollMaxQrOnce(true);
        } else if (maxQrSvg.value || maxQrPng.value) {
          await pollMaxQrOnce(false);
        } else {
          await startMaxQr();
        }
      } else if (maxMode.value === "token") {
        await loginMaxToken();
      } else if (maxStep.value === "code") {
        await signInMaxPhone();
      } else {
        await sendMaxCode(false);
      }
    } else if (props.provider === "vk") {
      if (vkMode.value === "qr") {
        const hasDigits =
          String(form.value.code || "").replace(/\D/g, "").length >= 4;
        if (vkStep.value === "code" || hasDigits) {
          await pollVkQrOnce({ submitCode: true });
        } else if (vkQrSvg.value || vkQrPng.value) {
          await pollVkQrOnce({ submitCode: false });
        } else {
          await startVkQr();
        }
      } else {
        await loginVkToken();
      }
    } else {
      await submitExternalConnection();
    }
  } catch (err) {
    error.value = extractError(err, "Не удалось выполнить операцию");
  } finally {
    busy.value = false;
  }
}

// --- Connection card actions ---

async function handleCheck(item) {
  busy.value = true;
  error.value = "";
  notice.value = "";
  try {
    await checkConnection(item.id);
    notice.value = `Сессия «${item.label}» успешно проверена.`;
  } catch (err) {
    error.value = extractError(err, "Ошибка проверки подключения");
  } finally {
    await loadConnections();
    busy.value = false;
  }
}

async function handleSync(item) {
  busy.value = true;
  error.value = "";
  notice.value = "";
  try {
    const res = await syncConnection(item.id);
    notice.value = `Синхронизация «${item.label}» завершена. Диалогов: ${res?.dialogs ?? 0}, заказов: ${res?.imported ?? 0}.`;
  } catch (err) {
    error.value = extractError(err, "Ошибка синхронизации подключения");
  } finally {
    await loadConnections();
    busy.value = false;
  }
}

async function handleToggleEnabled(item) {
  busy.value = true;
  error.value = "";
  notice.value = "";
  try {
    await updateConnection(item.id, { enabled: !item.enabled });
    notice.value = item.enabled
      ? `Подключение «${item.label}» приостановлено.`
      : `Подключение «${item.label}» включено.`;
    await loadConnections();
  } catch (err) {
    error.value = extractError(err, "Не удалось изменить статус подключения");
  } finally {
    busy.value = false;
  }
}

async function handleRevoke(item) {
  if (!window.confirm(`Сбросить сохранённую сессию для «${item.label}»?`)) {
    return;
  }
  busy.value = true;
  error.value = "";
  notice.value = "";
  try {
    await revokeConnectionCredentials(item.id);
    notice.value = `Сессия для «${item.label}» сброшена.`;
    await loadConnections();
  } catch (err) {
    error.value = extractError(err, "Не удалось сбросить сессию");
  } finally {
    busy.value = false;
  }
}

async function handleDelete(item) {
  if (
    !window.confirm(
      `Удалить подключение «${item.label}» и все связанные с ним диалоги?`
    )
  ) {
    return;
  }
  busy.value = true;
  error.value = "";
  notice.value = "";
  try {
    await deleteConnection(item.id);
    if (editingConnectionId.value === item.id) {
      resetForm();
    }
    notice.value = `Подключение «${item.label}» удалено.`;
    await loadConnections();
  } catch (err) {
    error.value = extractError(err, "Не удалось удалить подключение");
  } finally {
    busy.value = false;
  }
}

// --- Lifecycle & Provider watch ---

watch(
  () => props.provider,
  () => {
    error.value = "";
    notice.value = "";
    resetForm();
    void loadConnections();
    if (props.provider === "kwork") {
      void loadKworkSettings();
    }
  }
);

onMounted(() => {
  void loadConnections();
  if (props.provider === "kwork") {
    void loadKworkSettings();
  }
});

onUnmounted(() => {
  stopAllTimers();
});
</script>

<style scoped>
.connections-panel {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.banner {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 14px;
  border-radius: 6px;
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

.card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 18px 20px;
}

.card-header-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 8px;
}

.card h3 {
  margin: 0;
  font-size: 16px;
}

.muted {
  color: var(--text-muted);
  font-size: 13px;
  margin: 0 0 12px;
}

.hint {
  color: var(--text-muted);
  font-size: 12px;
  margin: 0;
}

.checkbox-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  font-weight: 500;
  cursor: pointer;
  margin-bottom: 6px;
}

.form-stack {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.field-row {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 12px;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 13px;
  font-weight: 500;
}

.field input,
.field textarea {
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 4px;
  background: var(--surface);
  color: var(--text);
}

.field input:focus,
.field textarea:focus {
  outline: none;
  border-color: var(--primary);
}

.field input:disabled {
  background: var(--bg);
  color: var(--text-muted);
}

.optional-details {
  border: 1px dashed var(--border);
  border-radius: 6px;
  padding: 8px 12px;
  font-size: 13px;
}

.optional-details summary {
  cursor: pointer;
  color: var(--primary);
  font-weight: 500;
}

.optional-details[open] summary {
  margin-bottom: 10px;
}

.mode-switch {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.mode-btn {
  padding: 6px 14px;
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

.qr-box {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
}

.qr-frame {
  width: 220px;
  height: 220px;
  padding: 10px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: #fff;
  display: flex;
  align-items: center;
  justify-content: center;
}

.qr-img {
  width: 196px;
  height: 196px;
  object-fit: contain;
  display: block;
}

.form-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 4px;
}

.section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}

.section-head h3 {
  margin: 0;
  font-size: 16px;
}

.empty-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 20px;
  color: var(--text-muted);
  font-size: 14px;
}

.connections-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(310px, 1fr));
  gap: 14px;
}

.conn-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.conn-card-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.conn-avatar {
  width: 36px;
  height: 36px;
  border-radius: 8px;
  background: #deebff;
  color: var(--primary);
  font-weight: 700;
  font-size: 13px;
  display: flex;
  align-items: center;
  justify-content: center;
}

.status-pill {
  font-size: 12px;
  font-weight: 600;
  padding: 2px 9px;
  border-radius: 12px;
}

.pill-connected {
  background: #e3fcef;
  color: #006644;
}

.pill-needs-login {
  background: #fffae6;
  color: #974f0c;
}

.pill-error {
  background: #ffebe6;
  color: #bf2600;
}

.pill-disabled {
  background: var(--bg);
  color: var(--text-muted);
  border: 1px solid var(--border);
}

.conn-title {
  margin: 4px 0 0;
  font-size: 15px;
}

.conn-identity {
  margin: 0;
  font-size: 13px;
  color: var(--text-muted);
  word-break: break-word;
}

.cap-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.chip {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 7px;
  border-radius: 4px;
  background: #deebff;
  color: var(--primary);
}

.chip-muted {
  background: var(--bg);
  color: var(--text-muted);
}

.conn-sync {
  margin: 0;
  font-size: 12px;
  color: var(--text-muted);
}

.conn-error-banner {
  padding: 8px 10px;
  border-radius: 4px;
  background: #ffebe6;
  color: #bf2600;
  font-size: 12px;
  word-break: break-word;
}

.conn-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: auto;
  padding-top: 6px;
}

.btn-sm {
  padding: 5px 10px;
  font-size: 12px;
}

.btn.danger-outline {
  background: var(--surface);
  color: var(--danger);
  border: 1px solid #ffbdad;
}

.btn.danger-outline:hover {
  background: #ffebe6;
}
</style>
