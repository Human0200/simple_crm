<template>
  <div class="orders-page">
    <header>
      <router-link to="/" class="back-link">← К доске</router-link>
      <h1>Заявки</h1>
      <button
        v-if="canManageOrders"
        type="button"
        class="btn"
        @click="openCreateModal"
      >
        + Добавить заказ
      </button>
    </header>

    <div v-if="notice" class="banner banner-success">
      <span>{{ notice }}</span>
      <button type="button" class="banner-close" @click="notice = ''" aria-label="Закрыть">×</button>
    </div>
    <div v-if="pageError" class="banner banner-error">
      <span>{{ pageError }}</span>
      <button type="button" class="banner-close" @click="pageError = ''" aria-label="Закрыть">×</button>
    </div>

    <section class="filters-bar">
      <input
        v-model="search"
        type="search"
        class="filter-search"
        placeholder="Поиск по названию, описанию, источнику..."
        aria-label="Поиск по заявкам"
      />

      <select v-model="scope" class="filter-select" aria-label="Фильтр статуса">
        <option value="inbox">Входящие</option>
        <option value="offered">С откликом</option>
        <option value="pipeline">В задачах</option>
        <option value="rejected">Отклонённые</option>
        <option value="all">Все</option>
      </select>

      <select v-model="analysisFilter" class="filter-select" aria-label="Фильтр анализа ИИ">
        <option value="all">Любой анализ</option>
        <option value="analyzed">С анализом ИИ</option>
        <option value="unanalyzed">Без анализа</option>
      </select>

      <input
        v-model="minScore"
        type="number"
        min="0"
        max="100"
        class="filter-score"
        placeholder="Балл от"
        aria-label="Минимальный балл ИИ"
      />

      <select v-model="sourceFilter" class="filter-select" aria-label="Фильтр источника">
        <option value="">Все источники</option>
        <option v-for="s in sources" :key="s.id" :value="String(s.id)">
          {{ s.name }}
        </option>
      </select>

      <span class="count-badge">{{ filteredOrders.length }} заявок</span>

      <button
        type="button"
        class="btn secondary"
        :disabled="loading"
        @click="refreshData"
      >
        {{ loading ? "Обновление…" : "Обновить" }}
      </button>
    </section>

    <section class="orders-list">
      <div v-if="loading && orders.length === 0" class="empty-card">
        Загрузка заявок…
      </div>

      <article
        v-for="order in filteredOrders"
        :key="order.id"
        class="order-card"
        tabindex="0"
        role="button"
        @click="openOrder(order)"
        @keydown.enter.prevent="openOrder(order)"
        @keydown.space.prevent="openOrder(order)"
      >
        <div class="order-card-main">
          <div class="order-card-top">
            <strong class="order-title">{{ order.title }}</strong>
            <div class="order-badges">
              <span
                v-if="orderScore(order) !== null"
                class="score-badge"
                :class="scoreClass(orderScore(order))"
                :title="'Оценка ИИ: ' + orderScore(order) + '/100'"
              >
                ИИ: {{ orderScore(order) }}/100
              </span>
              <span class="status-pill" :class="orderStatus(order).tone">
                {{ orderStatus(order).label }}
              </span>
            </div>
          </div>

          <p class="order-preview">{{ plainDescription(order.description) || "Без описания" }}</p>

          <div class="order-meta">
            <span class="source-tag">{{ resolveSourceName(order) }}</span>
            <span>· {{ formatDate(order.created_at) }}</span>
            <span v-if="order.offer_sent_at" class="offer-meta">
              · Отклик {{ formatDate(order.offer_sent_at) }}
              <template v-if="order.offer_price"> · {{ formatRub(order.offer_price) }}</template>
              <template v-if="order.offer_days"> · {{ order.offer_days }} дн.</template>
            </span>
          </div>
        </div>
      </article>

      <div v-if="!loading && filteredOrders.length === 0" class="empty-card">
        <p class="empty-title">{{ emptyStateTitle }}</p>
        <p class="muted">{{ emptyStateHint }}</p>
      </div>
    </section>

    <!-- Create Order Modal -->
    <div v-if="showCreateModal" class="overlay" @click.self="closeCreateModal">
      <form class="modal modal-sm" @submit.prevent="submitCreateOrder">
        <div class="modal-header">
          <h2>Добавить заказ</h2>
          <button type="button" class="close-btn" @click="closeCreateModal" aria-label="Закрыть">×</button>
        </div>

        <label class="field">
          <span>Название *</span>
          <input
            v-model="createForm.title"
            type="text"
            maxlength="500"
            placeholder="Например: Разработка Telegram-бота"
            required
          />
        </label>

        <label class="field">
          <span>Описание *</span>
          <textarea
            v-model="createForm.description"
            rows="6"
            placeholder="Требования, бюджет, сроки и детали заказа"
            required
          ></textarea>
        </label>

        <label class="field">
          <span>Ссылка на оригинал</span>
          <input
            v-model="createForm.url"
            type="url"
            placeholder="https://..."
          />
        </label>

        <label class="field">
          <span>Источник</span>
          <select v-model="createForm.source_id">
            <option value="">Ручной ввод</option>
            <option v-for="s in sources" :key="s.id" :value="String(s.id)">
              {{ s.name }}
            </option>
          </select>
        </label>

        <p v-if="createError" class="error-text">{{ createError }}</p>

        <div class="modal-actions">
          <button type="button" class="btn secondary" @click="closeCreateModal">Отмена</button>
          <button type="submit" class="btn" :disabled="createLoading">
            {{ createLoading ? "Сохранение…" : "Сохранить заказ" }}
          </button>
        </div>
      </form>
    </div>

    <!-- Order Detail Modal -->
    <div v-if="selectedOrder" class="overlay" @click.self="closeOrderDetail">
      <div class="modal modal-detail">
        <div class="modal-header">
          <div class="detail-title-wrap">
            <h2>{{ selectedOrder.title }}</h2>
            <span class="status-pill" :class="orderStatus(selectedOrder).tone">
              {{ orderStatus(selectedOrder).label }}
            </span>
          </div>
          <button type="button" class="close-btn" @click="closeOrderDetail" aria-label="Закрыть">×</button>
        </div>

        <div v-if="detailError" class="banner banner-error compact">
          <span>{{ detailError }}</span>
          <button type="button" class="banner-close" @click="detailError = ''" aria-label="Закрыть">×</button>
        </div>
        <div v-if="detailNotice" class="banner banner-success compact">
          <span>{{ detailNotice }}</span>
          <button
            v-if="lastConvertedTaskId && selectedOrder.task_id === lastConvertedTaskId"
            type="button"
            class="inline-link-btn"
            @click="openLinkedTask(lastConvertedTaskId)"
          >
            Открыть задачу #{{ lastConvertedTaskId }} →
          </button>
          <button type="button" class="banner-close" @click="detailNotice = ''" aria-label="Закрыть">×</button>
        </div>

        <div class="detail-grid">
          <!-- Left column -->
          <div class="detail-main">
            <div class="detail-meta-row">
              <span class="source-pill">{{ resolveSourceName(selectedOrder) }}</span>
              <span class="muted">Заявка #{{ selectedOrder.id }}</span>
              <span class="muted">· {{ formatDate(selectedOrder.created_at) }}</span>
              <a
                v-if="safeHttpUrl(selectedOrder.url)"
                :href="safeHttpUrl(selectedOrder.url)"
                target="_blank"
                rel="noopener noreferrer"
                class="external-link"
              >
                {{ urlHost(selectedOrder.url) }} ↗
              </a>
            </div>

            <div v-if="selectedOrder.offer_sent_at" class="offer-sent-banner">
              <strong>Отклик отправлен:</strong> {{ formatDate(selectedOrder.offer_sent_at) }}
              <template v-if="selectedOrder.offer_price"> · {{ formatRub(selectedOrder.offer_price) }}</template>
              <template v-if="selectedOrder.offer_days"> · {{ selectedOrder.offer_days }} дн.</template>
            </div>

            <section class="detail-section">
              <h3>Описание</h3>
              <div class="description-box">
                {{ plainDescription(selectedOrder.description) || "Без описания" }}
              </div>
            </section>

            <div v-if="selectedOrder.analysis_error" class="banner banner-error compact">
              <span>
                Ошибка ИИ-анализа: {{ selectedOrder.analysis_error }}
                <template v-if="selectedOrder.analysis_attempts">
                  (попыток: {{ selectedOrder.analysis_attempts }})
                </template>
              </span>
            </div>

            <section v-if="selectedOrder.analysis" class="detail-section ai-section">
              <div class="section-head">
                <h3>ИИ-анализ</h3>
                <span v-if="selectedOrder.analysis.analyzed_at" class="muted small">
                  {{ formatDate(selectedOrder.analysis.analyzed_at) }}
                </span>
              </div>

              <div v-if="orderScore(selectedOrder) !== null" class="score-bar-block">
                <div class="score-bar-head">
                  <span>Оценка соответствия</span>
                  <strong :class="scoreClass(orderScore(selectedOrder))">
                    {{ orderScore(selectedOrder) }} / 100
                  </strong>
                </div>
                <div class="score-track">
                  <div
                    class="score-fill"
                    :class="scoreClass(orderScore(selectedOrder))"
                    :style="{ width: clampScore(orderScore(selectedOrder)) + '%' }"
                  ></div>
                </div>
              </div>

              <p v-if="selectedOrder.analysis.summary" class="ai-summary">
                {{ selectedOrder.analysis.summary }}
              </p>

              <div
                v-if="Array.isArray(selectedOrder.analysis.technologies) && selectedOrder.analysis.technologies.length"
                class="ai-subblock"
              >
                <div class="sublabel">Технологии</div>
                <div class="chips">
                  <span
                    v-for="(tech, idx) in selectedOrder.analysis.technologies"
                    :key="idx"
                    class="chip"
                  >
                    {{ tech }}
                  </span>
                </div>
              </div>

              <div
                v-if="Array.isArray(selectedOrder.analysis.risks) && selectedOrder.analysis.risks.length"
                class="ai-subblock"
              >
                <div class="sublabel">Риски и вопросы</div>
                <ul class="risks-list">
                  <li v-for="(risk, idx) in selectedOrder.analysis.risks" :key="idx">{{ risk }}</li>
                </ul>
              </div>

              <div v-if="selectedOrder.analysis.recommendation" class="ai-subblock">
                <div class="sublabel">Рекомендация</div>
                <p class="ai-text">{{ selectedOrder.analysis.recommendation }}</p>
              </div>

              <div v-if="selectedOrder.analysis.model" class="muted small">
                Модель: {{ selectedOrder.analysis.model }}
              </div>

              <div v-if="selectedOrder.analysis.response_draft" class="ai-subblock draft-block">
                <div class="section-head">
                  <div class="sublabel">Черновик отклика</div>
                  <button
                    type="button"
                    class="btn secondary btn-sm"
                    @click="copyText(selectedOrder.analysis.response_draft, 'Черновик отклика скопирован')"
                  >
                    Копировать
                  </button>
                </div>
                <div class="draft-text">{{ selectedOrder.analysis.response_draft }}</div>
              </div>
            </section>
          </div>

          <!-- Right column actions -->
          <aside class="detail-side">
            <div v-if="latestOfferJob && latestOfferJob.status" class="job-status-box" :class="'job-' + latestOfferJob.status">
              <div class="job-status-head">
                <strong>Статус Kwork-отклика</strong>
                <span class="job-pill">{{ offerJobStatusLabel(latestOfferJob.status) }}</span>
              </div>
              <div v-if="latestOfferJob.attempts" class="muted small">
                Попытки: {{ latestOfferJob.attempts }}/{{ latestOfferJob.max_attempts || 5 }}
              </div>
              <div v-if="latestOfferJob.last_error" class="job-error">
                {{ latestOfferJob.last_error }}
              </div>
              <div v-if="latestOfferJob.result" class="small">
                {{ typeof latestOfferJob.result === "string" ? latestOfferJob.result : JSON.stringify(latestOfferJob.result) }}
              </div>
            </div>

            <div class="side-actions">
              <template v-if="canManageOrders">
                <button
                  v-if="isKworkOrder(selectedOrder)"
                  type="button"
                  class="btn full-width"
                  :disabled="Boolean(busyAction)"
                  @click="openKworkOfferModal(selectedOrder)"
                >
                  {{ busyAction === "compose" ? "Подготовка отклика…" : "Отправить отклик" }}
                </button>

                <button
                  type="button"
                  class="btn secondary full-width"
                  :disabled="!settings.ai_configured || Boolean(busyAction)"
                  :title="!settings.ai_configured ? 'ИИ-провайдер не настроен в Интеграциях' : ''"
                  @click="runAnalyze(selectedOrder)"
                >
                  {{
                    busyAction === "analyze"
                      ? "Анализ…"
                      : selectedOrder.analysis
                        ? "Повторить анализ"
                        : "Анализировать с ИИ"
                  }}
                </button>

                <button
                  v-if="!selectedOrder.task_id"
                  type="button"
                  class="btn full-width"
                  :disabled="Boolean(busyAction)"
                  @click="openConvertModal"
                >
                  Создать задачу
                </button>
              </template>

              <button
                v-if="selectedOrder.task_id"
                type="button"
                class="btn full-width"
                @click="openLinkedTask(selectedOrder.task_id)"
              >
                Открыть задачу #{{ selectedOrder.task_id }}
              </button>

              <template v-if="canManageOrders">
                <button
                  type="button"
                  class="btn secondary full-width"
                  :disabled="Boolean(busyAction)"
                  @click="toggleOfferSent(selectedOrder)"
                >
                  {{
                    busyAction === "mark-offer"
                      ? "Сохранение…"
                      : selectedOrder.offer_sent_at
                        ? "Снять отметку"
                        : "Отклик отправлен"
                  }}
                </button>

                <button
                  type="button"
                  class="btn secondary full-width"
                  :disabled="Boolean(busyAction) || Boolean(selectedOrder.task_id)"
                  :title="selectedOrder.task_id ? 'По заявке уже создана задача' : ''"
                  @click="toggleReject(selectedOrder)"
                >
                  {{
                    busyAction === "reject"
                      ? "Сохранение…"
                      : selectedOrder.rejected_at
                        ? "Вернуть во входящие"
                        : "Отказаться"
                  }}
                </button>

                <button
                  v-if="!selectedOrder.task_id"
                  type="button"
                  class="btn secondary danger-outline full-width"
                  :disabled="Boolean(busyAction)"
                  @click="removeOrder(selectedOrder)"
                >
                  {{ busyAction === "delete" ? "Удаление…" : "Удалить заказ" }}
                </button>
              </template>

              <a
                v-if="safeHttpUrl(selectedOrder.url)"
                :href="safeHttpUrl(selectedOrder.url)"
                target="_blank"
                rel="noopener noreferrer"
                class="btn secondary full-width link-as-btn"
              >
                Открыть оригинал ↗
              </a>
            </div>

            <p v-if="!settings.ai_configured && canManageOrders" class="muted small side-hint">
              ИИ-провайдер не подключён. Настройте его в разделе «Интеграции».
            </p>
          </aside>
        </div>
      </div>
    </div>

    <!-- Convert-to-Task Modal -->
    <div v-if="showConvertModal && selectedOrder" class="overlay overlay-top" @click.self="closeConvertModal">
      <form class="modal modal-md" @submit.prevent="submitConvertOrder">
        <div class="modal-header">
          <h2>Создать задачу из заявки</h2>
          <button type="button" class="close-btn" @click="closeConvertModal" aria-label="Закрыть">×</button>
        </div>

        <p class="muted small">Заявка #{{ selectedOrder.id }}: {{ selectedOrder.title }}</p>

        <div class="form-grid-2">
          <label class="field">
            <span>Воронка</span>
            <select v-model="convertForm.funnel_id">
              <option value="">По умолчанию</option>
              <option v-for="f in funnels" :key="f.id" :value="String(f.id)">
                {{ f.name }}
              </option>
            </select>
          </label>

          <label class="field">
            <span>Стадия</span>
            <select v-model="convertForm.stage_id" :disabled="convertStagesLoading">
              <option value="">Первая стадия</option>
              <option v-for="st in convertStages" :key="st.id" :value="String(st.id)">
                {{ st.name }}
              </option>
            </select>
          </label>
        </div>

        <label class="field">
          <span>Клиент (необязательно)</span>
          <select v-model="convertForm.client_id">
            <option value="">Без клиента</option>
            <option v-for="c in clients" :key="c.id" :value="String(c.id)">
              {{ c.name }}<template v-if="c.company"> — {{ c.company }}</template>
            </option>
          </select>
        </label>

        <div class="form-grid-2">
          <label class="field">
            <span>Сумма, ₽ (необязательно)</span>
            <input
              v-model="convertForm.amount"
              type="number"
              min="0"
              step="any"
              placeholder="Например: 15000"
            />
          </label>

          <label class="field">
            <span>Срок (необязательно)</span>
            <input v-model="convertForm.due_date" type="date" />
          </label>
        </div>

        <div class="field">
          <span>Исполнители (необязательно)</span>
          <div class="assignee-list">
            <label v-for="u in assignableUsers" :key="u.id" class="assignee-item">
              <input
                v-model="convertForm.assignee_ids"
                type="checkbox"
                :value="u.id"
              />
              <span>{{ u.full_name }}</span>
            </label>
            <span v-if="assignableUsers.length === 0" class="muted small">
              Нет доступных исполнителей
            </span>
          </div>
        </div>

        <p v-if="convertError" class="error-text">{{ convertError }}</p>

        <div class="modal-actions">
          <button type="button" class="btn secondary" @click="closeConvertModal">Отмена</button>
          <button type="submit" class="btn" :disabled="convertLoading">
            {{ convertLoading ? "Создание…" : "Создать задачу" }}
          </button>
        </div>
      </form>
    </div>

    <!-- Kwork Offer Modal -->
    <div v-if="showOfferModal && selectedOrder" class="overlay overlay-top" @click.self="closeOfferModal">
      <div class="modal modal-lg">
        <div class="modal-header">
          <h2>{{ offerDraft?.title || "Отправить отклик на Kwork" }}</h2>
          <button type="button" class="close-btn" @click="closeOfferModal" aria-label="Закрыть">×</button>
        </div>

        <p v-if="offerDraft?.hint" class="muted small">{{ offerDraft.hint }}</p>

        <div
          v-if="latestOfferJob && latestOfferJob.status"
          class="job-status-box"
          :class="'job-' + latestOfferJob.status"
        >
          <div class="job-status-head">
            <strong>Задача отправки #{{ latestOfferJob.id }}</strong>
            <span class="job-pill">{{ offerJobStatusLabel(latestOfferJob.status) }}</span>
          </div>
          <div v-if="latestOfferJob.attempts" class="muted small">
            Попытки: {{ latestOfferJob.attempts }}/{{ latestOfferJob.max_attempts || 5 }}
          </div>
          <div v-if="latestOfferJob.last_error" class="job-error">
            {{ latestOfferJob.last_error }}
          </div>
          <div v-if="latestOfferJob.result" class="small">
            {{ typeof latestOfferJob.result === "string" ? latestOfferJob.result : JSON.stringify(latestOfferJob.result) }}
          </div>
        </div>

        <div class="form-grid-2">
          <label class="field">
            <span>Цена, ₽ (500..1 000 000)</span>
            <input
              v-model.number="offerForm.price"
              type="number"
              min="500"
              max="1000000"
              step="1"
            />
          </label>

          <label class="field">
            <span>Срок, дней (1..60)</span>
            <input
              v-model.number="offerForm.days"
              type="number"
              min="1"
              max="60"
              step="1"
            />
          </label>
        </div>

        <label class="field">
          <div class="field-head">
            <span>Текст отклика</span>
            <span
              class="char-counter"
              :class="{ invalid: offerTextLength < 150 || offerTextLength > 8000 }"
            >
              {{ offerTextLength }} / 150 мин. (макс. 8000)
            </span>
          </div>
          <textarea
            v-model="offerForm.text"
            rows="10"
            placeholder="Введите текст отклика (не менее 150 символов)..."
          ></textarea>
        </label>

        <p v-if="offerValidationError" class="error-text">{{ offerValidationError }}</p>
        <p v-if="offerError" class="error-text">{{ offerError }}</p>
        <p v-if="offerNotice" class="success-text">{{ offerNotice }}</p>

        <div class="offer-actions">
          <button
            type="button"
            class="btn"
            :disabled="!canSubmitKworkOffer"
            :title="!offerDraft?.can_submit ? 'Подключите аккаунт Kwork в Интеграциях' : ''"
            @click="runSubmitKworkOffer"
          >
            {{ offerSubmitting || offerPolling ? "Отправка на Kwork…" : "Отправить на Kwork" }}
          </button>

          <button
            type="button"
            class="btn secondary"
            :disabled="!settings.ai_configured || offerComposing || offerSubmitting"
            :title="!settings.ai_configured ? 'ИИ-провайдер не настроен' : ''"
            @click="regenerateOfferAi"
          >
            {{ offerComposing ? "Генерация…" : "Пересобрать ИИ" }}
          </button>

          <button
            type="button"
            class="btn secondary"
            :disabled="!offerForm.text.trim()"
            @click="copyOfferText"
          >
            Копировать
          </button>

          <a
            v-if="safeHttpUrl(offerDraft?.offer_url)"
            :href="safeHttpUrl(offerDraft.offer_url)"
            target="_blank"
            rel="noopener noreferrer"
            class="btn secondary link-as-btn"
          >
            Открыть форму вручную ↗
          </a>

          <button type="button" class="btn secondary" @click="closeOfferModal">
            Закрыть
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, reactive, computed, watch, onMounted, onUnmounted } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useAuthStore } from "../stores/auth";
import { onRealtimeEvent } from "../realtime";
import {
  listOrders,
  getOrder,
  createOrder,
  analyzeOrder,
  rejectOrder,
  convertOrder,
  deleteOrder,
  composeOffer,
  submitOffer,
  getLatestOfferJob,
  getOfferJob,
  markOfferSent,
} from "../api/orders";
import { listSources, getSettings } from "../api/sources";
import { listFunnels } from "../api/funnels";
import { listStages } from "../api/stages";
import { listClients } from "../api/clients";
import { listAssignableUsers } from "../api/tasks";

const auth = useAuthStore();
const route = useRoute();
const router = useRouter();

const canManageOrders = computed(() =>
  Boolean(auth.user?.is_admin || auth.capabilities?.can_create)
);

const orders = ref([]);
const sources = ref([]);
const settings = ref({ ai_configured: false, ai_model: "" });
const loading = ref(false);
const pageError = ref("");
const notice = ref("");

// Filters
const search = ref("");
const scope = ref("inbox");
const analysisFilter = ref("all");
const minScore = ref("");
const sourceFilter = ref("");

// Create Order Modal
const showCreateModal = ref(false);
const createLoading = ref(false);
const createError = ref("");
const createForm = reactive({
  title: "",
  description: "",
  url: "",
  source_id: "",
});

// Order Detail Modal
const selectedOrder = ref(null);
const busyAction = ref("");
const detailError = ref("");
const detailNotice = ref("");
const lastConvertedTaskId = ref(null);
const latestOfferJob = ref(null);

// Convert-to-Task Modal
const showConvertModal = ref(false);
const convertLoading = ref(false);
const convertError = ref("");
const funnels = ref([]);
const convertStages = ref([]);
const convertStagesLoading = ref(false);
const clients = ref([]);
const assignableUsers = ref([]);
const convertDataLoaded = ref(false);
const convertForm = reactive({
  funnel_id: "",
  stage_id: "",
  client_id: "",
  assignee_ids: [],
  amount: "",
  due_date: "",
});

// Kwork Offer Modal
const showOfferModal = ref(false);
const offerDraft = ref(null);
const offerComposing = ref(false);
const offerSubmitting = ref(false);
const offerPolling = ref(false);
const offerError = ref("");
const offerNotice = ref("");
const offerForm = reactive({
  price: 3000,
  days: 3,
  text: "",
});

let pollTimer = null;
let pollStartedAt = 0;
let activePollJobId = null;
let activePollOrderId = null;
let unsubscribeRealtime = null;

const POLL_INTERVAL_MS = 2500;
const POLL_TIMEOUT_MS = 15 * 60 * 1000;

function safeHttpUrl(raw) {
  if (!raw || typeof raw !== "string") return null;
  const trimmed = raw.trim();
  if (!trimmed) return null;
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? parsed.href : null;
  } catch {
    return null;
  }
}

function urlHost(raw) {
  const safe = safeHttpUrl(raw);
  if (!safe) return "";
  try {
    return new URL(safe).hostname.replace(/^www\./, "");
  } catch {
    return "";
  }
}

function plainDescription(value) {
  if (!value || typeof value !== "string") return "";
  const trimmed = value.trim();
  if (!trimmed) return "";
  if (!/<\/?(?:p|div|br|a|ul|ol|li|span|strong|b|em|h[1-6]|tr|td|table|script|style)\b/i.test(trimmed)) {
    return trimmed;
  }
  try {
    const doc = new DOMParser().parseFromString(trimmed, "text/html");
    doc.querySelectorAll("script,style,iframe,object").forEach((n) => n.remove());
    doc.querySelectorAll("br").forEach((n) => n.replaceWith("\n"));
    doc.querySelectorAll("p,div,li,h1,h2,h3,h4,h5,h6,section,tr").forEach((n) => n.append("\n"));
    return (doc.body.textContent || "")
      .replace(/\u00a0/g, " ")
      .replace(/\n[\t ]+/g, "\n")
      .replace(/\n{3,}/g, "\n\n")
      .trim();
  } catch {
    return trimmed.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
  }
}

function formatDate(iso) {
  if (!iso) return "—";
  const str = String(iso);
  const hasTz = /[zZ]|[+-]\d{2}:?\d{2}$/.test(str);
  const d = new Date(hasTz ? str : `${str}Z`);
  if (Number.isNaN(d.getTime())) return str;
  return d.toLocaleString("ru-RU", { dateStyle: "short", timeStyle: "short" });
}

function formatRub(val) {
  const num = Number(val);
  if (!Number.isFinite(num)) return String(val);
  return `${num.toLocaleString("ru-RU")} ₽`;
}

function extractError(e, fallback) {
  const detail = e?.response?.data?.detail;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail) && detail.length) {
    return detail.map((d) => d?.msg || String(d)).join("; ");
  }
  return e?.message || fallback;
}

function resolveSource(order) {
  if (!order) return null;
  if (order.source_id != null) {
    return sources.value.find((s) => s.id === order.source_id) || null;
  }
  return null;
}

function resolveSourceName(order) {
  if (!order) return "Ручной ввод";
  if (order.source_name) return order.source_name;
  const src = resolveSource(order);
  if (src?.name) return src.name;
  const host = urlHost(order.url);
  return host || "Ручной ввод";
}

function isKworkOrder(order) {
  if (!order) return false;
  if (order.source_kind === "kwork") return true;
  const src = resolveSource(order);
  if (src?.kind === "kwork") return true;
  const safe = safeHttpUrl(order.url);
  if (!safe) return false;
  try {
    const host = new URL(safe).hostname.toLowerCase();
    return host === "kwork.ru" || host.endsWith(".kwork.ru");
  } catch {
    return false;
  }
}

function orderScore(order) {
  const score = order?.analysis?.score;
  if (typeof score === "number" && Number.isFinite(score)) return Math.round(score);
  return null;
}

function clampScore(score) {
  return Math.max(0, Math.min(100, Number(score) || 0));
}

function scoreClass(score) {
  if (score >= 75) return "score-high";
  if (score >= 45) return "score-mid";
  return "score-low";
}

function orderStatus(order) {
  if (order.task_id) return { label: "В задаче", tone: "tone-pipeline" };
  if (order.rejected_at) return { label: "Отказ", tone: "tone-rejected" };
  if (order.offer_sent_at) return { label: "Отклик отправлен", tone: "tone-offered" };
  return { label: "Входящая", tone: "tone-inbox" };
}

function offerJobStatusLabel(st) {
  const map = {
    queued: "В очереди",
    running: "Отправляется",
    retry: "Повторная попытка",
    succeeded: "Отправлено",
    failed: "Ошибка",
    cancelled: "Отменено",
  };
  return map[st] || st;
}

const filteredOrders = computed(() => {
  const q = search.value.trim().toLowerCase();
  const minVal = minScore.value !== "" && minScore.value !== null ? Number(minScore.value) : null;
  const srcId = sourceFilter.value ? Number(sourceFilter.value) : null;

  return orders.value.filter((o) => {
    // Scope filter
    if (scope.value === "inbox" && (o.task_id || o.offer_sent_at || o.rejected_at)) return false;
    if (scope.value === "offered" && (o.task_id || o.rejected_at || !o.offer_sent_at)) return false;
    if (scope.value === "pipeline" && !o.task_id) return false;
    if (scope.value === "rejected" && (o.task_id || !o.rejected_at)) return false;

    // Analysis filter
    if (analysisFilter.value === "analyzed" && !o.analysis) return false;
    if (analysisFilter.value === "unanalyzed" && o.analysis) return false;

    // Minimum AI score
    if (minVal !== null && Number.isFinite(minVal)) {
      const sc = orderScore(o);
      if (sc === null || sc < minVal) return false;
    }

    // Source filter
    if (srcId !== null && o.source_id !== srcId) return false;

    // Search
    if (q) {
      const hay = [o.title, plainDescription(o.description), resolveSourceName(o)]
        .join(" ")
        .toLowerCase();
      if (!hay.includes(q)) return false;
    }

    return true;
  });
});

const emptyStateTitle = computed(() => {
  if (search.value.trim()) return "Заявки не найдены";
  if (scope.value === "inbox") return "Входящие разобраны";
  if (scope.value === "offered") return "Нет заявок с откликом";
  if (scope.value === "pipeline") return "Нет заявок в задачах";
  if (scope.value === "rejected") return "Нет отклонённых заявок";
  return "Заявок пока нет";
});

const emptyStateHint = computed(() => {
  if (search.value.trim()) return "Попробуйте изменить поисковый запрос или фильтры.";
  if (scope.value === "inbox") return "Заявки с задачей, откликом или отказом скрыты. Переключите фильтр при необходимости.";
  return "Измените параметры фильтра или добавьте новый заказ.";
});

function upsertOrder(updated) {
  if (!updated || updated.id == null) return;
  const idx = orders.value.findIndex((o) => o.id === updated.id);
  if (idx >= 0) {
    orders.value[idx] = updated;
  } else {
    orders.value.unshift(updated);
  }
  if (selectedOrder.value?.id === updated.id) {
    selectedOrder.value = updated;
  }
}

async function refreshData() {
  loading.value = true;
  pageError.value = "";
  try {
    const [orderRows, sourceRows, conf] = await Promise.all([
      listOrders({ include_rejected: true, limit: 500 }),
      listSources().catch(() => []),
      getSettings().catch(() => ({ ai_configured: false, ai_model: "" })),
    ]);
    orders.value = Array.isArray(orderRows) ? orderRows : [];
    sources.value = Array.isArray(sourceRows) ? sourceRows : [];
    settings.value = conf || { ai_configured: false, ai_model: "" };
    if (selectedOrder.value) {
      const fresh = orders.value.find((o) => o.id === selectedOrder.value.id);
      if (fresh) selectedOrder.value = fresh;
    }
  } catch (e) {
    pageError.value = extractError(e, "Не удалось загрузить заявки");
  } finally {
    loading.value = false;
  }
}

async function openOrder(order) {
  stopOfferPolling();
  selectedOrder.value = order;
  detailError.value = "";
  detailNotice.value = "";
  lastConvertedTaskId.value = null;
  latestOfferJob.value = null;

  if (String(route.query.order || "") !== String(order.id)) {
    router.replace({ query: { ...route.query, order: String(order.id) } });
  }

  try {
    const job = await getLatestOfferJob(order.id);
    if (selectedOrder.value?.id === order.id) {
      latestOfferJob.value = job?.id ? job : null;
      if (job?.order) upsertOrder(job.order);
    }
  } catch {
    // Non-critical if no offer job exists
  }
}

function closeOrderDetail() {
  stopOfferPolling();
  showOfferModal.value = false;
  showConvertModal.value = false;
  selectedOrder.value = null;
  latestOfferJob.value = null;
  detailError.value = "";
  detailNotice.value = "";
  if (route.query.order) {
    const nextQuery = { ...route.query };
    delete nextQuery.order;
    router.replace({ query: nextQuery });
  }
}

async function openFromQuery() {
  const raw = route.query.order;
  if (!raw) return;
  const id = Number(raw);
  if (!Number.isFinite(id) || id <= 0) return;
  if (selectedOrder.value?.id === id) return;
  const existing = orders.value.find((o) => o.id === id);
  if (existing) {
    await openOrder(existing);
    return;
  }
  try {
    const fetched = await getOrder(id);
    upsertOrder(fetched);
    await openOrder(fetched);
  } catch (e) {
    pageError.value = extractError(e, `Заявка #${id} не найдена`);
  }
}

// Create Order Modal
function openCreateModal() {
  createForm.title = "";
  createForm.description = "";
  createForm.url = "";
  createForm.source_id = "";
  createError.value = "";
  showCreateModal.value = true;
}

function closeCreateModal() {
  showCreateModal.value = false;
  createError.value = "";
}

async function submitCreateOrder() {
  createError.value = "";
  createLoading.value = true;
  try {
    const payload = {
      title: createForm.title.trim(),
      description: createForm.description.trim(),
      url: createForm.url.trim(),
      source_id: createForm.source_id ? Number(createForm.source_id) : null,
    };
    const created = await createOrder(payload);
    upsertOrder(created);
    closeCreateModal();
    notice.value = "Заказ добавлен";
    await openOrder(created);
  } catch (e) {
    createError.value = extractError(e, "Не удалось создать заказ");
  } finally {
    createLoading.value = false;
  }
}

// Detail actions
async function runAnalyze(order) {
  busyAction.value = "analyze";
  detailError.value = "";
  detailNotice.value = "";
  try {
    const updated = await analyzeOrder(order.id);
    upsertOrder(updated);
    detailNotice.value = "ИИ-анализ выполнен";
  } catch (e) {
    detailError.value = extractError(e, "Не удалось выполнить ИИ-анализ");
  } finally {
    busyAction.value = "";
  }
}

async function toggleOfferSent(order) {
  busyAction.value = "mark-offer";
  detailError.value = "";
  detailNotice.value = "";
  const nextSent = !order.offer_sent_at;
  try {
    const updated = await markOfferSent(order.id, { sent: nextSent });
    upsertOrder(updated);
    detailNotice.value = nextSent ? "Отмечено: отклик отправлен" : "Отметка об отклике снята";
  } catch (e) {
    detailError.value = extractError(e, "Не удалось обновить статус отклика");
  } finally {
    busyAction.value = "";
  }
}

async function toggleReject(order) {
  if (order.task_id) return;
  busyAction.value = "reject";
  detailError.value = "";
  detailNotice.value = "";
  const nextRejected = !order.rejected_at;
  try {
    const updated = await rejectOrder(order.id, nextRejected);
    upsertOrder(updated);
    detailNotice.value = nextRejected ? "Заявка отмечена как отказ" : "Заявка возвращена во входящие";
  } catch (e) {
    detailError.value = extractError(e, "Не удалось обновить статус заявки");
  } finally {
    busyAction.value = "";
  }
}

async function removeOrder(order) {
  if (order.task_id) return;
  if (!confirm(`Удалить заказ «${order.title}»? Это действие нельзя отменить.`)) return;
  busyAction.value = "delete";
  detailError.value = "";
  try {
    await deleteOrder(order.id);
    orders.value = orders.value.filter((o) => o.id !== order.id);
    closeOrderDetail();
    notice.value = "Заказ удалён";
  } catch (e) {
    detailError.value = extractError(e, "Не удалось удалить заказ");
  } finally {
    busyAction.value = "";
  }
}

function openLinkedTask(taskId) {
  router.push({ name: "board", query: { task: String(taskId) } });
}

async function copyText(text, successMsg) {
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    detailNotice.value = successMsg;
  } catch {
    detailError.value = "Не удалось скопировать в буфер обмена";
  }
}

// Convert-to-Task Modal
async function loadConvertReferenceData() {
  if (convertDataLoaded.value) return;
  const [fList, cList, uList] = await Promise.all([
    listFunnels().catch(() => []),
    listClients().catch(() => []),
    listAssignableUsers().catch(() => []),
  ]);
  funnels.value = Array.isArray(fList) ? fList : [];
  clients.value = Array.isArray(cList) ? cList : [];
  assignableUsers.value = Array.isArray(uList) ? uList : [];
  convertDataLoaded.value = true;
}

async function loadStagesForFunnel(funnelId) {
  convertStagesLoading.value = true;
  try {
    const rows = await listStages(funnelId ? Number(funnelId) : undefined);
    convertStages.value = Array.isArray(rows) ? rows : [];
    if (
      convertForm.stage_id &&
      !convertStages.value.some((s) => String(s.id) === String(convertForm.stage_id))
    ) {
      convertForm.stage_id = "";
    }
  } catch {
    convertStages.value = [];
  } finally {
    convertStagesLoading.value = false;
  }
}

watch(
  () => convertForm.funnel_id,
  (val) => {
    if (showConvertModal.value) {
      loadStagesForFunnel(val);
    }
  }
);

async function openConvertModal() {
  if (!selectedOrder.value) return;
  convertError.value = "";
  convertForm.client_id = "";
  convertForm.assignee_ids = [];
  convertForm.amount = selectedOrder.value.offer_price ? String(selectedOrder.value.offer_price) : "";
  convertForm.due_date = "";
  convertForm.stage_id = "";
  showConvertModal.value = true;

  await loadConvertReferenceData();
  const defaultFunnel = funnels.value.find((f) => f.is_default) || funnels.value[0];
  convertForm.funnel_id = defaultFunnel ? String(defaultFunnel.id) : "";
  await loadStagesForFunnel(convertForm.funnel_id);
}

function closeConvertModal() {
  showConvertModal.value = false;
  convertError.value = "";
}

async function submitConvertOrder() {
  if (!selectedOrder.value) return;
  convertError.value = "";
  convertLoading.value = true;
  try {
    const payload = {
      funnel_id: convertForm.funnel_id ? Number(convertForm.funnel_id) : null,
      stage_id: convertForm.stage_id ? Number(convertForm.stage_id) : null,
      client_id: convertForm.client_id ? Number(convertForm.client_id) : null,
      assignee_ids: [...convertForm.assignee_ids],
      due_date: convertForm.due_date || null,
      amount: convertForm.amount !== "" && convertForm.amount !== null ? Number(convertForm.amount) : null,
    };
    const createdTask = await convertOrder(selectedOrder.value.id, payload);
    const updatedOrder = {
      ...selectedOrder.value,
      task_id: createdTask.id,
      rejected_at: null,
    };
    upsertOrder(updatedOrder);
    lastConvertedTaskId.value = createdTask.id;
    closeConvertModal();
    detailNotice.value = `Создана задача #${createdTask.id}`;
  } catch (e) {
    convertError.value = extractError(e, "Не удалось создать задачу из заявки");
  } finally {
    convertLoading.value = false;
  }
}

// Kwork Offer Modal
const offerTextLength = computed(() => offerForm.text.trim().length);

const offerValidationError = computed(() => {
  const price = Number(offerForm.price);
  if (!Number.isInteger(price) || price < 500 || price > 1000000) {
    return "Цена должна быть целым числом от 500 до 1 000 000 ₽";
  }
  const days = Number(offerForm.days);
  if (!Number.isInteger(days) || days < 1 || days > 60) {
    return "Срок должен быть целым числом от 1 до 60 дней";
  }
  const len = offerTextLength.value;
  if (len < 150) {
    return `Текст отклика должен содержать не менее 150 символов (сейчас ${len})`;
  }
  if (len > 8000) {
    return `Текст отклика не должен превышать 8000 символов (сейчас ${len})`;
  }
  return "";
});

const canSubmitKworkOffer = computed(() => {
  if (!offerDraft.value?.can_submit) return false;
  if (selectedOrder.value?.offer_sent_at) return false;
  if (offerSubmitting.value || offerPolling.value || offerComposing.value) return false;
  return !offerValidationError.value;
});

function stopOfferPolling() {
  if (pollTimer !== null) {
    clearTimeout(pollTimer);
    pollTimer = null;
  }
  offerPolling.value = false;
  activePollJobId = null;
  activePollOrderId = null;
}

async function openKworkOfferModal(order) {
  busyAction.value = "compose";
  detailError.value = "";
  offerError.value = "";
  offerNotice.value = "";
  try {
    const [draft, job] = await Promise.all([
      composeOffer(order.id, true),
      getLatestOfferJob(order.id).catch(() => null),
    ]);
    offerDraft.value = draft;
    offerForm.text = draft.text || "";
    offerForm.price = Number(draft.price) || 3000;
    offerForm.days = Number(draft.days) || 3;
    latestOfferJob.value = job?.id ? job : null;
    if (job?.order) upsertOrder(job.order);
    showOfferModal.value = true;
  } catch (e) {
    detailError.value = extractError(e, "Не удалось подготовить отклик на Kwork");
  } finally {
    busyAction.value = "";
  }
}

function closeOfferModal() {
  stopOfferPolling();
  showOfferModal.value = false;
  offerError.value = "";
  offerNotice.value = "";
}

async function regenerateOfferAi() {
  if (!selectedOrder.value) return;
  offerComposing.value = true;
  offerError.value = "";
  offerNotice.value = "";
  try {
    const draft = await composeOffer(selectedOrder.value.id, true);
    offerDraft.value = draft;
    offerForm.text = draft.text || "";
    if (draft.price) offerForm.price = Number(draft.price);
    if (draft.days) offerForm.days = Number(draft.days);
    offerNotice.value = draft.ai_used ? "Текст отклика пересобран с помощью ИИ" : "Загружен шаблон отклика";
  } catch (e) {
    offerError.value = extractError(e, "Не удалось пересобрать отклик");
  } finally {
    offerComposing.value = false;
  }
}

async function copyOfferText() {
  if (!offerForm.text.trim()) return;
  try {
    await navigator.clipboard.writeText(offerForm.text);
    offerNotice.value = "Текст отклика скопирован";
  } catch {
    offerError.value = "Не удалось скопировать текст";
  }
}

function scheduleNextPoll(orderId, jobId) {
  if (Date.now() - pollStartedAt >= POLL_TIMEOUT_MS) {
    stopOfferPolling();
    offerError.value = "Отправка всё ещё выполняется в фоне. Статус обновится автоматически.";
    return;
  }
  pollTimer = setTimeout(() => pollOfferJobOnce(orderId, jobId), POLL_INTERVAL_MS);
}

async function pollOfferJobOnce(orderId, jobId) {
  if (activePollJobId !== jobId || activePollOrderId !== orderId) return;
  try {
    const job = await getOfferJob(orderId, jobId);
    if (activePollJobId !== jobId) return;
    latestOfferJob.value = job;
    if (job.order) upsertOrder(job.order);

    if (job.status === "succeeded") {
      stopOfferPolling();
      offerNotice.value = "Отклик успешно отправлен на Kwork";
      detailNotice.value = "Отклик успешно отправлен на Kwork";
      return;
    }
    if (job.status === "failed" || job.status === "cancelled") {
      stopOfferPolling();
      offerError.value = job.last_error || "Не удалось отправить отклик на Kwork";
      return;
    }
    offerNotice.value = `Отправка на Kwork… попытка ${job.attempts || 0}/${job.max_attempts || 5}`;
    scheduleNextPoll(orderId, jobId);
  } catch (e) {
    stopOfferPolling();
    offerError.value = extractError(e, "Ошибка проверки статуса отправки");
  }
}

async function runSubmitKworkOffer() {
  if (!selectedOrder.value || !canSubmitKworkOffer.value) return;
  const orderId = selectedOrder.value.id;
  offerSubmitting.value = true;
  offerError.value = "";
  offerNotice.value = "Ставим отправку в очередь…";
  try {
    const queued = await submitOffer(orderId, {
      text: offerForm.text.trim(),
      price: Number(offerForm.price),
      days: Number(offerForm.days),
    });
    latestOfferJob.value = queued;
    if (queued.order) upsertOrder(queued.order);
    offerNotice.value = queued.message || "Отправка поставлена в очередь…";

    activePollJobId = queued.id;
    activePollOrderId = orderId;
    pollStartedAt = Date.now();
    offerPolling.value = true;
    scheduleNextPoll(orderId, queued.id);
  } catch (e) {
    offerError.value = extractError(e, "Не удалось поставить отправку в очередь");
    offerNotice.value = "";
  } finally {
    offerSubmitting.value = false;
  }
}

async function handleRealtimeEvent(event) {
  if (!event || event.type !== "kwork_offer_result") return;
  const eventOrderId = Number(event.order_id);
  if (!Number.isFinite(eventOrderId)) return;

  if (activePollOrderId === eventOrderId) {
    stopOfferPolling();
  }

  try {
    const [freshOrder, freshJob] = await Promise.all([
      getOrder(eventOrderId).catch(() => null),
      selectedOrder.value?.id === eventOrderId
        ? getLatestOfferJob(eventOrderId).catch(() => null)
        : Promise.resolve(null),
    ]);
    if (freshOrder) upsertOrder(freshOrder);
    if (selectedOrder.value?.id === eventOrderId && freshJob?.id) {
      latestOfferJob.value = freshJob;
    }
  } catch {
    // ignore background refresh error
  }

  if (selectedOrder.value?.id === eventOrderId) {
    if (event.ok) {
      offerError.value = "";
      offerNotice.value = "Отклик успешно отправлен на Kwork";
      detailNotice.value = "Отклик успешно отправлен на Kwork";
    } else {
      offerNotice.value = "";
      offerError.value = event.error || "Не удалось отправить отклик на Kwork";
      detailError.value = event.error || "Не удалось отправить отклик на Kwork";
    }
  } else if (event.ok) {
    notice.value = `Отклик отправлен на Kwork: ${event.title || `#${eventOrderId}`}`;
  }
}

watch(
  () => route.query.order,
  () => {
    openFromQuery();
  }
);

onMounted(async () => {
  unsubscribeRealtime = onRealtimeEvent((ev) => {
    handleRealtimeEvent(ev);
  });
  await refreshData();
  await openFromQuery();
});

onUnmounted(() => {
  stopOfferPolling();
  unsubscribeRealtime?.();
});
</script>

<style scoped>
.orders-page {
  padding: 24px;
  max-width: 1180px;
  margin: 0 auto;
}

header {
  display: flex;
  align-items: center;
  gap: 16px;
  margin-bottom: 18px;
}

.back-link {
  color: var(--primary);
  font-size: 13px;
  text-decoration: none;
}

h1 {
  margin: 0;
  font-size: 20px;
  flex: 1;
}

.banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 14px;
  border-radius: 6px;
  font-size: 13px;
  margin-bottom: 14px;
}

.banner.compact {
  margin-bottom: 12px;
}

.banner-success {
  background: #e3fcef;
  border: 1px solid #abf5d1;
  color: #006644;
}

.banner-error {
  background: #ffebe6;
  border: 1px solid #ffbdad;
  color: #bf2600;
}

.banner-close {
  border: none;
  background: transparent;
  color: inherit;
  font-size: 18px;
  line-height: 1;
  padding: 0 4px;
}

.inline-link-btn {
  border: none;
  background: transparent;
  color: var(--primary);
  font-weight: 600;
  font-size: 13px;
  text-decoration: underline;
  margin-left: auto;
}

.filters-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 12px 14px;
  margin-bottom: 16px;
}

.filter-search {
  flex: 1 1 240px;
  min-width: 180px;
  padding: 7px 10px;
  border: 1px solid var(--border);
  border-radius: 6px;
}

.filter-select,
.filter-score {
  padding: 7px 10px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--surface);
  color: var(--text);
}

.filter-score {
  width: 100px;
}

.count-badge {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-muted);
  background: var(--bg);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 4px 10px;
}

.orders-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.order-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 14px 16px;
  cursor: pointer;
  transition: border-color 0.15s, box-shadow 0.15s;
}

.order-card:hover,
.order-card:focus-visible {
  border-color: var(--primary);
  box-shadow: 0 2px 8px rgba(9, 30, 66, 0.08);
  outline: none;
}

.order-card-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  margin-bottom: 6px;
}

.order-title {
  font-size: 15px;
  line-height: 1.35;
  color: var(--text);
}

.order-badges {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.order-preview {
  margin: 0 0 8px;
  font-size: 13px;
  color: var(--text-muted);
  line-height: 1.45;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  white-space: pre-line;
}

.order-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12px;
  color: var(--text-muted);
}

.source-tag {
  font-weight: 600;
  color: var(--text);
}

.offer-meta {
  color: #006644;
  font-weight: 500;
}

.score-badge {
  font-size: 11px;
  font-weight: 700;
  padding: 3px 8px;
  border-radius: 10px;
}

.score-badge.score-high {
  background: #e3fcef;
  color: #006644;
}

.score-badge.score-mid {
  background: #fffae6;
  color: #974f0c;
}

.score-badge.score-low {
  background: #ffebe6;
  color: #bf2600;
}

.status-pill {
  font-size: 11px;
  font-weight: 600;
  padding: 3px 8px;
  border-radius: 10px;
  white-space: nowrap;
}

.status-pill.tone-inbox {
  background: var(--bg);
  color: var(--text-muted);
  border: 1px solid var(--border);
}

.status-pill.tone-offered {
  background: #e3fcef;
  color: #006644;
}

.status-pill.tone-pipeline {
  background: #deebff;
  color: #0747a6;
}

.status-pill.tone-rejected {
  background: #ffebe6;
  color: #bf2600;
}

.empty-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 32px 20px;
  text-align: center;
}

.empty-title {
  margin: 0 0 6px;
  font-size: 15px;
  font-weight: 600;
}

.muted {
  color: var(--text-muted);
}

.small {
  font-size: 12px;
}

.overlay {
  position: fixed;
  inset: 0;
  background: rgba(9, 30, 66, 0.54);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 50;
  padding: 20px;
}

.overlay-top {
  z-index: 60;
}

.modal {
  background: var(--surface);
  border-radius: 10px;
  padding: 22px 24px;
  max-height: 90vh;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 12px;
  box-shadow: 0 12px 32px rgba(9, 30, 66, 0.25);
}

.modal-sm {
  width: 520px;
  max-width: 100%;
}

.modal-md {
  width: 580px;
  max-width: 100%;
}

.modal-lg {
  width: 720px;
  max-width: 100%;
}

.modal-detail {
  width: 980px;
  max-width: 100%;
}

.modal-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
}

.modal-header h2 {
  margin: 0;
  font-size: 18px;
  line-height: 1.3;
}

.detail-title-wrap {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.close-btn {
  border: none;
  background: transparent;
  font-size: 24px;
  line-height: 1;
  color: var(--text-muted);
  padding: 0 4px;
}

.close-btn:hover {
  color: var(--text);
}

.detail-grid {
  display: grid;
  grid-template-columns: 1fr 270px;
  gap: 20px;
  align-items: start;
}

.detail-main {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}

.detail-meta-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 13px;
}

.source-pill {
  background: var(--bg);
  border: 1px solid var(--border);
  border-radius: 4px;
  padding: 2px 8px;
  font-weight: 600;
  font-size: 12px;
}

.external-link {
  color: var(--primary);
  text-decoration: none;
  font-weight: 500;
}

.external-link:hover {
  text-decoration: underline;
}

.offer-sent-banner {
  background: #e3fcef;
  border: 1px solid #abf5d1;
  color: #006644;
  border-radius: 6px;
  padding: 8px 12px;
  font-size: 13px;
}

.detail-section {
  background: var(--bg);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 14px;
}

.detail-section h3 {
  margin: 0 0 8px;
  font-size: 13px;
  text-transform: uppercase;
  color: var(--text-muted);
  letter-spacing: 0.03em;
}

.section-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

.section-head h3 {
  margin: 0;
}

.description-box {
  white-space: pre-wrap;
  font-size: 14px;
  line-height: 1.5;
  color: var(--text);
  overflow-wrap: anywhere;
}

.ai-section {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.score-bar-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.score-bar-head {
  display: flex;
  justify-content: space-between;
  font-size: 13px;
}

.score-bar-head strong.score-high {
  color: #006644;
}

.score-bar-head strong.score-mid {
  color: #974f0c;
}

.score-bar-head strong.score-low {
  color: #bf2600;
}

.score-track {
  height: 8px;
  background: var(--border);
  border-radius: 4px;
  overflow: hidden;
}

.score-fill {
  height: 100%;
  border-radius: 4px;
  transition: width 0.2s;
}

.score-fill.score-high {
  background: #36b37e;
}

.score-fill.score-mid {
  background: #ffab00;
}

.score-fill.score-low {
  background: #de350b;
}

.ai-summary,
.ai-text {
  margin: 0;
  font-size: 13px;
  line-height: 1.5;
}

.ai-subblock {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.sublabel {
  font-size: 11px;
  font-weight: 700;
  text-transform: uppercase;
  color: var(--text-muted);
}

.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.chip {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 3px 9px;
  font-size: 12px;
}

.risks-list {
  margin: 0;
  padding-left: 18px;
  font-size: 13px;
  line-height: 1.45;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.draft-block {
  border-top: 1px solid var(--border);
  padding-top: 10px;
}

.draft-text {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 10px 12px;
  white-space: pre-wrap;
  font-size: 13px;
  line-height: 1.5;
}

.btn-sm {
  padding: 4px 10px;
  font-size: 12px;
}

.detail-side {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.side-actions {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.full-width {
  width: 100%;
  text-align: center;
}

.link-as-btn {
  display: inline-block;
  text-decoration: none;
}

.danger-outline {
  color: var(--danger);
  border-color: #ffbdad;
}

.danger-outline:hover {
  background: #ffebe6;
}

.side-hint {
  margin: 0;
  line-height: 1.4;
}

.job-status-box {
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 10px 12px;
  background: var(--bg);
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
}

.job-status-box.job-succeeded {
  background: #e3fcef;
  border-color: #abf5d1;
}

.job-status-box.job-failed,
.job-status-box.job-cancelled {
  background: #ffebe6;
  border-color: #ffbdad;
}

.job-status-box.job-queued,
.job-status-box.job-running,
.job-status-box.job-retry {
  background: #deebff;
  border-color: #b3d4ff;
}

.job-status-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.job-pill {
  font-weight: 700;
  font-size: 11px;
}

.job-error {
  color: #bf2600;
  word-break: break-word;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  font-weight: 600;
  color: var(--text-muted);
}

.field input,
.field textarea,
.field select {
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 6px;
  color: var(--text);
  background: var(--surface);
  font-weight: 400;
}

.field-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.char-counter {
  font-size: 11px;
  font-weight: 600;
  color: #006644;
}

.char-counter.invalid {
  color: var(--danger);
}

.form-grid-2 {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}

.assignee-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 150px;
  overflow-y: auto;
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 8px 10px;
  background: var(--bg);
}

.assignee-item {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  font-weight: 400;
  color: var(--text);
  cursor: pointer;
}

.modal-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 4px;
}

.offer-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 4px;
}

.success-text {
  color: #006644;
  font-size: 13px;
  margin: 0;
}

@media (max-width: 820px) {
  .detail-grid {
    grid-template-columns: 1fr;
  }

  .form-grid-2 {
    grid-template-columns: 1fr;
  }
}
</style>
