<template>
  <div class="integrations-page">
    <header class="page-header">
      <router-link to="/" class="back-link">← К доске</router-link>
      <h1>Интеграции</h1>
    </header>

    <nav class="admin-nav">
      <button
        v-for="tab in tabs"
        :key="tab.id"
        type="button"
        class="nav-tab"
        :class="{ active: activeTab === tab.id }"
        @click="selectTab(tab.id)"
      >
        {{ tab.label }}
      </button>
    </nav>

    <div v-if="globalNotice" class="banner banner-success">
      <span>{{ globalNotice }}</span>
      <button
        type="button"
        class="banner-close"
        aria-label="Закрыть"
        @click="globalNotice = ''"
      >
        ×
      </button>
    </div>

    <div v-if="globalError" class="banner banner-error">
      <span>{{ globalError }}</span>
      <button
        type="button"
        class="banner-close"
        aria-label="Закрыть"
        @click="globalError = ''"
      >
        ×
      </button>
    </div>

    <!-- ================================================================ -->
    <!-- TAB 1: SOURCES                                                   -->
    <!-- ================================================================ -->
    <section v-if="activeTab === 'sources'" class="tab-stack">
      <div class="card">
        <div class="section-head">
          <div>
            <h2>Каталог готовых источников</h2>
            <p class="hint">
              Проверенные публичные RSS-ленты заказов. Нажмите «Добавить», чтобы открыть форму с заполненными параметрами.
            </p>
          </div>
        </div>

        <div v-if="sourcePresets.length === 0" class="muted">
          Каталог пресетов пуст.
        </div>
        <div v-else class="presets-grid">
          <article
            v-for="preset in sourcePresets"
            :key="preset.id || preset.url"
            class="preset-card"
          >
            <div class="item-head">
              <div class="item-title-row">
                <span class="kind-badge">{{ sourceKindLabel(preset.kind) }}</span>
                <strong>{{ preset.name }}</strong>
              </div>
              <button
                type="button"
                class="btn btn-sm"
                :disabled="hasSourceUrl(preset.url)"
                @click="openSourceFromPreset(preset)"
              >
                {{ hasSourceUrl(preset.url) ? "Уже добавлен" : "Добавить" }}
              </button>
            </div>
            <div class="item-meta">
              <a
                v-if="safeExternalUrl(preset.url)"
                :href="safeExternalUrl(preset.url)"
                target="_blank"
                rel="noopener noreferrer"
                class="ext-link"
              >
                {{ preset.url }}
              </a>
              <code v-else>{{ preset.url }}</code>
            </div>
            <p v-if="preset.description" class="item-desc">
              {{ preset.description }}
            </p>
            <div v-if="preset.include_keywords" class="kv-line">
              <span class="kv-label">Ключевые слова:</span>
              <span>{{ preset.include_keywords }}</span>
            </div>
            <div v-if="preset.exclude_keywords" class="kv-line">
              <span class="kv-label">Исключить:</span>
              <span>{{ preset.exclude_keywords }}</span>
            </div>
          </article>
        </div>
      </div>

      <div class="card">
        <div class="section-head">
          <div>
            <h2>Подключённые источники ({{ sources.length }})</h2>
            <p class="hint">
              Источники Kwork создаются автоматически при подключении аккаунта Kwork во вкладке «Каналы».
            </p>
          </div>
          <div class="inline-form">
            <button
              type="button"
              class="btn secondary btn-sm"
              :disabled="sourcesLoading"
              @click="loadSourcesTab"
            >
              {{ sourcesLoading ? "Обновление…" : "Обновить" }}
            </button>
            <button
              type="button"
              class="btn btn-sm"
              @click="openCreateSourceModal"
            >
              + Добавить источник
            </button>
          </div>
        </div>

        <p v-if="sourcesLoading && sources.length === 0" class="muted">
          Загрузка источников…
        </p>
        <p v-else-if="sources.length === 0" class="muted">
          Источников пока нет. Добавьте пресет выше или создайте источник вручную.
        </p>

        <div v-else class="items-list">
          <div v-for="s in sources" :key="s.id" class="rule-block">
            <div class="rule-header">
              <div class="item-title-row">
                <span class="kind-badge">{{ sourceKindLabel(s.kind) }}</span>
                <strong>{{ s.name }}</strong>
                <span class="badge" :class="s.enabled ? 'on' : 'off'">
                  {{ s.enabled ? "вкл" : "пауза" }}
                </span>
              </div>
              <div class="rule-actions">
                <button
                  type="button"
                  class="link-btn"
                  :disabled="!s.enabled || syncingSourceId === s.id"
                  @click="handleSyncSource(s)"
                >
                  {{ syncingSourceId === s.id ? "Синхронизация…" : "Синхронизировать" }}
                </button>
                <button
                  type="button"
                  class="link-btn"
                  @click="openEditSourceModal(s)"
                >
                  Редактировать
                </button>
                <button
                  type="button"
                  class="link-btn"
                  :disabled="busySourceId === s.id"
                  @click="handleToggleSource(s)"
                >
                  {{ s.enabled ? "Пауза" : "Включить" }}
                </button>
                <button
                  type="button"
                  class="link-btn danger"
                  :disabled="busySourceId === s.id"
                  @click="handleDeleteSource(s)"
                >
                  Удалить
                </button>
              </div>
            </div>

            <div class="rule-meta">
              <a
                v-if="safeExternalUrl(s.url)"
                :href="safeExternalUrl(s.url)"
                target="_blank"
                rel="noopener noreferrer"
                class="ext-link"
              >
                {{ s.url }}
              </a>
              <code v-else>{{ s.url }}</code>
              <span> · интервал: {{ formatInterval(s.sync_interval_seconds) }}</span>
              <span v-if="s.kind === 'kwork'"> · макс. откликов: {{ s.max_offers }}</span>
              <span>
                · последняя синхронизация:
                {{ s.last_synced_at ? formatDate(s.last_synced_at) : "не выполнялась" }}
              </span>
            </div>

            <div v-if="s.include_keywords" class="kv-line">
              <span class="kv-label">Включать:</span>
              <span>{{ s.include_keywords }}</span>
            </div>
            <div v-if="s.exclude_keywords" class="kv-line">
              <span class="kv-label">Исключать:</span>
              <span>{{ s.exclude_keywords }}</span>
            </div>
            <div v-if="s.last_error" class="inline-error-box">
              Ошибка: {{ s.last_error }}
            </div>
          </div>
        </div>
      </div>

      <!-- Create / Edit Source Modal -->
      <div v-if="showSourceModal" class="overlay" @click.self="closeSourceModal">
        <div class="rule-modal">
          <h3>{{ editingSourceId ? "Редактировать источник" : "Новый источник" }}</h3>
          <form class="stack-form" @submit.prevent="submitSourceForm">
            <label>
              Тип источника
              <select
                v-model="sourceForm.kind"
                :disabled="editingSourceKind === 'kwork'"
                required
              >
                <option value="rss">RSS / Atom</option>
                <option value="telegram">Telegram-канал</option>
                <option value="max">MAX-чат</option>
                <option v-if="editingSourceKind === 'kwork'" value="kwork">
                  Kwork (управляется через Каналы)
                </option>
              </select>
            </label>
            <p class="hint">
              Источники Kwork создаются автоматически при подключении аккаунта Kwork во вкладке «Каналы».
            </p>

            <label>
              Название *
              <input
                v-model="sourceForm.name"
                type="text"
                maxlength="200"
                required
                placeholder="Например: FL.ru — заказы"
              />
            </label>

            <label>
              URL / идентификатор *
              <input
                v-model="sourceForm.url"
                type="text"
                maxlength="2000"
                required
                :placeholder="sourceUrlPlaceholder(sourceForm.kind)"
              />
            </label>

            <div class="two-col">
              <label>
                Интервал синхронизации (минуты)
                <input
                  v-model.number="sourceForm.sync_interval_minutes"
                  type="number"
                  min="0.5"
                  max="60"
                  step="0.5"
                  required
                />
              </label>

              <label>
                Макс. откликов (для Kwork)
                <input
                  v-model.number="sourceForm.max_offers"
                  type="number"
                  min="1"
                  max="200"
                  required
                />
              </label>
            </div>

            <label>
              Ключевые слова (включать, через запятую)
              <textarea
                v-model="sourceForm.include_keywords"
                rows="3"
                placeholder="python, vue, crm, api, интеграц"
              ></textarea>
            </label>

            <label>
              Стоп-слова (исключать, через запятую)
              <textarea
                v-model="sourceForm.exclude_keywords"
                rows="2"
                placeholder="вакансия, стажировка, резюме"
              ></textarea>
            </label>

            <label class="checkbox-row">
              <input v-model="sourceForm.enabled" type="checkbox" />
              Источник включён
            </label>

            <p v-if="sourceFormError" class="error-text">{{ sourceFormError }}</p>

            <div class="inline-form">
              <button type="submit" class="btn" :disabled="sourceSaving">
                {{ sourceSaving ? "Сохранение…" : editingSourceId ? "Сохранить" : "Создать" }}
              </button>
              <button
                type="button"
                class="btn secondary"
                :disabled="sourceSaving"
                @click="closeSourceModal"
              >
                Отмена
              </button>
            </div>
          </form>
        </div>
      </div>
    </section>

    <!-- ================================================================ -->
    <!-- TAB 2: AI                                                        -->
    <!-- ================================================================ -->
    <section v-if="activeTab === 'ai'" class="card">
      <div class="section-head">
        <div>
          <h2>Настройки ИИ-провайдера</h2>
          <p class="hint">
            OpenAI-совместимый API для анализа заявок, оценки релевантности и генерации откликов.
          </p>
        </div>
        <span class="status-pill" :class="aiSettings.configured ? 'pill-ok' : 'pill-muted'">
          {{ aiSettings.configured ? "Подключён" : "Не настроен" }}
        </span>
      </div>

      <form class="stack-form" @submit.prevent="handleSaveAi">
        <label class="checkbox-row">
          <input v-model="aiForm.enabled" type="checkbox" />
          Интеграция ИИ включена
        </label>

        <label>
          Base URL *
          <input
            v-model="aiForm.base_url"
            type="url"
            required
            placeholder="https://routerai.ru/api/v1"
          />
        </label>

        <label>
          Модель *
          <input
            v-model="aiForm.model"
            type="text"
            required
            placeholder="deepseek/deepseek-v4-pro"
          />
        </label>

        <div v-if="aiSettings.presets?.length" class="preset-chips">
          <span class="muted">Пресеты моделей:</span>
          <button
            v-for="preset in aiSettings.presets"
            :key="preset"
            type="button"
            class="chip chip-btn"
            :class="{ active: aiForm.model === preset }"
            @click="aiForm.model = preset"
          >
            {{ preset }}
          </button>
        </div>

        <label>
          API-ключ
          <input
            v-model="aiForm.api_key"
            type="password"
            autocomplete="new-password"
            :placeholder="
              aiSettings.api_key_configured
                ? 'Ключ сохранён — оставьте пустым, чтобы не менять'
                : 'sk-...'
            "
          />
        </label>

        <p v-if="aiError" class="error-text">{{ aiError }}</p>
        <p v-if="aiNotice" class="ok-text">{{ aiNotice }}</p>

        <div class="inline-form">
          <button type="submit" class="btn" :disabled="aiSaving || aiTesting">
            {{ aiSaving ? "Сохранение…" : "Сохранить" }}
          </button>
          <button
            type="button"
            class="btn secondary"
            :disabled="aiSaving || aiTesting"
            @click="handleTestAi"
          >
            {{ aiTesting ? "Проверка…" : "Проверить подключение" }}
          </button>
        </div>
      </form>
    </section>

    <!-- ================================================================ -->
    <!-- TAB 3: CHANNELS                                                  -->
    <!-- ================================================================ -->
    <section v-if="activeTab === 'channels'" class="tab-stack">
      <nav class="sub-nav">
        <button
          v-for="p in channelProviders"
          :key="p.id"
          type="button"
          class="sub-tab"
          :class="{ active: activeProvider === p.id }"
          @click="activeProvider = p.id"
        >
          {{ p.label }}
        </button>
      </nav>

      <ChannelConnectionsPanel
        :key="activeProvider"
        :provider="activeProvider"
      />
    </section>

    <!-- ================================================================ -->
    <!-- TAB 4: AUTOMATIONS                                               -->
    <!-- ================================================================ -->
    <section v-if="activeTab === 'automations'" class="card">
      <div class="section-head">
        <div>
          <h2>Правила автоматизации ({{ automations.length }})</h2>
          <p class="hint">
            Событийные и периодические правила для заявок, задач, почты и каналов.
          </p>
        </div>
        <div class="inline-form">
          <button
            type="button"
            class="btn secondary btn-sm"
            :disabled="automationsLoading"
            @click="loadAutomationsTab"
          >
            {{ automationsLoading ? "Обновление…" : "Обновить" }}
          </button>
          <button
            type="button"
            class="btn btn-sm"
            @click="openCreateAutomationModal"
          >
            + Добавить правило
          </button>
        </div>
      </div>

      <p v-if="automationsLoading && automations.length === 0" class="muted">
        Загрузка правил…
      </p>
      <p v-else-if="automations.length === 0" class="muted">
        Правил автоматизации пока нет.
      </p>

      <div v-else class="items-list">
        <div v-for="rule in automations" :key="rule.id" class="rule-block">
          <div class="rule-header">
            <div class="item-title-row">
              <strong>{{ rule.name }}</strong>
              <code v-if="rule.workflow_key" class="key-tag">{{ rule.workflow_key }}</code>
              <span class="badge" :class="rule.enabled ? 'on' : 'off'">
                {{ rule.enabled ? "вкл" : "выкл" }}
              </span>
            </div>
            <div class="rule-actions">
              <button
                type="button"
                class="link-btn"
                @click="openEditAutomationModal(rule)"
              >
                Редактировать
              </button>
              <button
                type="button"
                class="link-btn"
                :disabled="busyAutomationId === rule.id"
                @click="handleToggleAutomation(rule)"
              >
                {{ rule.enabled ? "Выкл" : "Вкл" }}
              </button>
              <button
                type="button"
                class="link-btn danger"
                :disabled="busyAutomationId === rule.id"
                @click="handleDeleteAutomation(rule)"
              >
                Удалить
              </button>
            </div>
          </div>

          <div class="rule-meta">
            {{ automationSummary(rule) }}
            <span v-if="rule.last_run_at">
              · последний запуск: {{ formatDate(rule.last_run_at) }}
            </span>
          </div>
        </div>
      </div>

      <!-- Create / Edit Automation Modal -->
      <div
        v-if="showAutomationModal"
        class="overlay"
        @click.self="closeAutomationModal"
      >
        <div class="rule-modal wide-modal">
          <h3>
            {{ editingAutomationId ? "Редактировать правило" : "Новое правило автоматизации" }}
          </h3>
          <form class="stack-form" @submit.prevent="submitAutomationForm">
            <div class="two-col">
              <label>
                Название правила *
                <input
                  v-model="autoForm.name"
                  type="text"
                  maxlength="200"
                  required
                  placeholder="Например: Автосоздание задачи по заявке"
                />
              </label>

              <label>
                Ключ правила (workflow_key, необязательно)
                <input
                  v-model="autoForm.workflow_key"
                  type="text"
                  maxlength="100"
                  placeholder="order_auto_convert"
                />
              </label>
            </div>

            <label class="checkbox-row">
              <input v-model="autoForm.enabled" type="checkbox" />
              Правило включено
            </label>

            <h4 class="form-section-title">Событие (триггер)</h4>
            <label>
              Когда срабатывает *
              <select v-model="autoForm.event" required @change="onAutomationEventChange">
                <option
                  v-for="ev in WORKFLOW_EVENTS"
                  :key="ev.value"
                  :value="ev.value"
                >
                  {{ ev.label }}
                </option>
              </select>
            </label>

            <template v-if="autoForm.event === 'schedule'">
              <div class="three-col">
                <label>
                  Интервал
                  <select v-model="autoForm.schedule_interval">
                    <option value="daily">Ежедневно</option>
                    <option value="weekly">Еженедельно</option>
                  </select>
                </label>
                <label>
                  Время (ЧЧ:ММ)
                  <input
                    v-model="autoForm.schedule_time"
                    type="text"
                    pattern="[0-9]{2}:[0-9]{2}"
                    placeholder="09:00"
                    required
                  />
                </label>
                <label v-if="autoForm.schedule_interval === 'weekly'">
                  День недели
                  <select v-model.number="autoForm.schedule_weekday">
                    <option
                      v-for="(day, idx) in WEEKDAYS"
                      :key="idx"
                      :value="idx"
                    >
                      {{ day }}
                    </option>
                  </select>
                </label>
              </div>
            </template>

            <template v-if="autoForm.event === 'stage_changed'">
              <div class="two-col">
                <label>
                  Из стадии (необязательно)
                  <select v-model="autoForm.watch_from_stage_id">
                    <option value="">Любая стадия</option>
                    <option
                      v-for="s in conditionFunnelStages"
                      :key="s.id"
                      :value="s.id"
                    >
                      {{ stageFullName(s) }}
                    </option>
                  </select>
                </label>
                <label>
                  В стадию *
                  <select v-model="autoForm.watch_to_stage_id" required>
                    <option value="" disabled>Выберите стадию…</option>
                    <option
                      v-for="s in conditionFunnelStages"
                      :key="s.id"
                      :value="s.id"
                    >
                      {{ stageFullName(s) }}
                    </option>
                  </select>
                </label>
              </div>
            </template>

            <template
              v-if="
                autoForm.event === 'task_inactive' ||
                autoForm.event === 'client_inactive'
              "
            >
              <label>
                Дней без активности *
                <input
                  v-model.number="autoForm.inactivity_days"
                  type="number"
                  min="1"
                  max="3650"
                  required
                />
              </label>
            </template>

            <h4 class="form-section-title">Условия</h4>
            <div class="two-col">
              <label
                v-if="
                  autoForm.event === 'order_received' ||
                  autoForm.event === 'order_analyzed' ||
                  autoForm.event === 'order_converted'
                "
              >
                Источник заявки (необязательно)
                <select v-model="autoForm.condition_source_id">
                  <option value="">Любой источник</option>
                  <option v-for="s in sources" :key="s.id" :value="s.id">
                    {{ s.name }}
                  </option>
                </select>
              </label>

              <label v-if="autoForm.event === 'order_analyzed'">
                Минимальная оценка ИИ (0–100)
                <input
                  v-model="autoForm.minimum_score"
                  type="number"
                  min="0"
                  max="100"
                  placeholder="Например: 70"
                />
              </label>

              <label>
                Воронка условия (необязательно)
                <select v-model="autoForm.condition_funnel_id">
                  <option value="">Любая воронка</option>
                  <option v-for="f in funnels" :key="f.id" :value="f.id">
                    {{ f.name }}
                  </option>
                </select>
              </label>

              <label>
                Клиент (необязательно)
                <select v-model="autoForm.condition_client_id">
                  <option value="">Все клиенты</option>
                  <option v-for="c in clients" :key="c.id" :value="c.id">
                    {{ c.name }}
                  </option>
                </select>
              </label>
            </div>

            <div class="checks-row">
              <label class="checkbox-row">
                <input v-model="autoForm.condition_no_tasks" type="checkbox" />
                У клиента нет задач
              </label>
              <label class="checkbox-row">
                <input
                  v-model="autoForm.condition_no_stage_task"
                  type="checkbox"
                />
                Нет задачи клиента на стадии
              </label>
              <label class="checkbox-row">
                <input v-model="autoForm.active_task_only" type="checkbox" />
                Только активные задачи
              </label>
              <label class="checkbox-row">
                <input v-model="autoForm.require_result" type="checkbox" />
                Требуется результат
              </label>
            </div>

            <label v-if="autoForm.condition_no_stage_task">
              Стадия без задач *
              <select v-model="autoForm.condition_stage_id" required>
                <option value="" disabled>Выберите стадию…</option>
                <option
                  v-for="s in conditionFunnelStages"
                  :key="s.id"
                  :value="s.id"
                >
                  {{ stageFullName(s) }}
                </option>
              </select>
            </label>

            <h4 class="form-section-title">Действие</h4>
            <label>
              Что выполнить *
              <select v-model="autoForm.action_type" required>
                <option
                  v-if="
                    autoForm.event === 'order_received' ||
                    autoForm.event === 'order_analyzed'
                  "
                  value="convert_order"
                >
                  Конвертировать заявку в задачу
                </option>
                <option value="create_task">Создать задачу</option>
                <option value="move_tasks">Переместить задачу(и)</option>
                <option value="send_email">Отправить письмо</option>
              </select>
            </label>

            <p class="hint">
              Плейсхолдеры:
              <code>{task_title}</code>, <code>{order_title}</code>,
              <code>{order_url}</code>, <code>{source_title}</code>,
              <code>{source_stage}</code>, <code>{client_name}</code>,
              <code>{client_email}</code>, <code>{mail_subject}</code>,
              <code>{mail_body}</code>, <code>{message_body}</code>,
              <code>{date}</code>, <code>{rule}</code>.
            </p>

            <!-- Action: convert_order / create_task -->
            <template
              v-if="
                autoForm.action_type === 'create_task' ||
                autoForm.action_type === 'convert_order'
              "
            >
              <div class="two-col">
                <label>
                  Целевая воронка
                  <select v-model="autoForm.target_funnel_id">
                    <option value="">По умолчанию</option>
                    <option v-for="f in funnels" :key="f.id" :value="f.id">
                      {{ f.name }}
                    </option>
                  </select>
                </label>
                <label>
                  Целевая стадия
                  <select v-model="autoForm.target_stage_id">
                    <option value="">Первая стадия воронки</option>
                    <option
                      v-for="s in targetFunnelStages"
                      :key="s.id"
                      :value="s.id"
                      :disabled="
                        autoForm.action_type === 'create_task' &&
                        (s.is_final || s.requires_result)
                      "
                    >
                      {{ stageFullName(s) }}
                      {{
                        s.is_final || s.requires_result ? " (недоступна для создания)" : ""
                      }}
                    </option>
                  </select>
                </label>
              </div>

              <template v-if="autoForm.action_type === 'create_task'">
                <label>
                  Шаблон названия задачи *
                  <input
                    v-model="autoForm.title_template"
                    type="text"
                    required
                    placeholder="Например: Обработать {source_title}"
                  />
                </label>
                <label>
                  Шаблон описания задачи
                  <textarea
                    v-model="autoForm.description_template"
                    rows="3"
                    placeholder="Описание с плейсхолдерами…"
                  ></textarea>
                </label>
              </template>

              <div class="two-col">
                <label>
                  Постановщик
                  <select v-model="autoForm.creator_id">
                    <option value="">Администратор по умолчанию</option>
                    <option v-for="u in users" :key="u.id" :value="u.id">
                      {{ u.full_name }}
                    </option>
                  </select>
                </label>
                <label>
                  Срок через N дней (пусто = без срока)
                  <input
                    v-model="autoForm.due_offset_days"
                    type="number"
                    min="0"
                    max="3650"
                    placeholder="Например: 3"
                  />
                </label>
              </div>

              <div class="two-col">
                <label>
                  Исполнители (Ctrl/Cmd для выбора нескольких)
                  <select
                    v-model="autoForm.assignee_ids"
                    multiple
                    class="multi"
                  >
                    <option v-for="u in users" :key="u.id" :value="u.id">
                      {{ u.full_name }}
                    </option>
                  </select>
                </label>
                <label>
                  Наблюдатели
                  <select
                    v-model="autoForm.observer_ids"
                    multiple
                    class="multi"
                  >
                    <option v-for="u in users" :key="u.id" :value="u.id">
                      {{ u.full_name }}
                    </option>
                  </select>
                </label>
              </div>

              <label
                v-if="autoForm.action_type === 'create_task'"
                class="checkbox-row"
              >
                <input
                  v-model="autoForm.assign_source_assignees"
                  type="checkbox"
                />
                Копировать исполнителей из исходной задачи
              </label>
            </template>

            <!-- Action: move_tasks -->
            <template v-else-if="autoForm.action_type === 'move_tasks'">
              <label>
                Какие задачи перемещать
                <select v-model="autoForm.move_scope">
                  <option value="trigger_task">Задачу из события</option>
                  <option value="client_stage">Все задачи клиента на исходной стадии</option>
                  <option value="all_stage">Все задачи на исходной стадии</option>
                </select>
              </label>

              <div class="two-col">
                <label>
                  Со стадии (необязательно)
                  <select v-model="autoForm.move_from_stage_id">
                    <option value="">Любая стадия</option>
                    <option v-for="s in stages" :key="s.id" :value="s.id">
                      {{ stageFullName(s) }}
                    </option>
                  </select>
                </label>
                <label>
                  Целевая воронка
                  <select v-model="autoForm.target_funnel_id">
                    <option value="">Все воронки</option>
                    <option v-for="f in funnels" :key="f.id" :value="f.id">
                      {{ f.name }}
                    </option>
                  </select>
                </label>
              </div>

              <div class="two-col">
                <label>
                  На стадию *
                  <select v-model="autoForm.target_stage_id" required>
                    <option value="" disabled>Выберите стадию…</option>
                    <option
                      v-for="s in targetFunnelStages"
                      :key="s.id"
                      :value="s.id"
                    >
                      {{ stageFullName(s) }}
                    </option>
                  </select>
                </label>
                <label>
                  От имени пользователя
                  <select v-model="autoForm.creator_id">
                    <option value="">Администратор по умолчанию</option>
                    <option v-for="u in users" :key="u.id" :value="u.id">
                      {{ u.full_name }}
                    </option>
                  </select>
                </label>
              </div>
            </template>

            <!-- Action: send_email -->
            <template v-else-if="autoForm.action_type === 'send_email'">
              <label>
                Кому (email или шаблон) *
                <input
                  v-model="autoForm.email_to_template"
                  type="text"
                  required
                  placeholder="{client_email} или user@example.com"
                />
              </label>
              <label>
                Тема письма *
                <input
                  v-model="autoForm.title_template"
                  type="text"
                  required
                  placeholder="Тема письма"
                />
              </label>
              <label>
                Текст письма
                <textarea
                  v-model="autoForm.description_template"
                  rows="4"
                  placeholder="Текст письма…"
                ></textarea>
              </label>
              <label>
                От имени пользователя (для журнала)
                <select v-model="autoForm.creator_id">
                  <option value="">Администратор по умолчанию</option>
                  <option v-for="u in users" :key="u.id" :value="u.id">
                    {{ u.full_name }}
                  </option>
                </select>
              </label>
            </template>

            <p v-if="autoFormError" class="error-text">{{ autoFormError }}</p>

            <div class="inline-form">
              <button type="submit" class="btn" :disabled="autoSaving">
                {{
                  autoSaving
                    ? "Сохранение…"
                    : editingAutomationId
                      ? "Сохранить"
                      : "Создать правило"
                }}
              </button>
              <button
                type="button"
                class="btn secondary"
                :disabled="autoSaving"
                @click="closeAutomationModal"
              >
                Отмена
              </button>
            </div>
          </form>
        </div>
      </div>
    </section>

    <!-- ================================================================ -->
    <!-- TAB 5: MAIL                                                      -->
    <!-- ================================================================ -->
    <section v-if="activeTab === 'mail'" class="tab-stack">
      <!-- SMTP / IMAP Settings -->
      <div class="card">
        <div class="section-head">
          <div>
            <h2>Настройки почты (SMTP / IMAP)</h2>
            <p class="hint">
              Используется для отправки писем из задач, автоматизаций и приёма входящих ответов.
            </p>
          </div>
          <div class="inline-form">
            <span
              class="status-pill"
              :class="mailSettings.configured ? 'pill-ok' : 'pill-muted'"
            >
              SMTP: {{ mailSettings.configured ? "настроен" : "нет" }}
            </span>
            <span
              class="status-pill"
              :class="mailSettings.imap_configured ? 'pill-ok' : 'pill-muted'"
            >
              IMAP: {{ mailSettings.imap_configured ? "настроен" : "нет" }}
            </span>
          </div>
        </div>

        <form class="stack-form" @submit.prevent="handleSaveMailSettings">
          <h4 class="form-section-title">Отправка (SMTP)</h4>
          <div class="two-col">
            <label>
              SMTP-сервер
              <input
                v-model="mailForm.smtp_host"
                type="text"
                placeholder="smtp.yandex.ru"
              />
            </label>
            <label>
              SMTP-порт
              <input
                v-model.number="mailForm.smtp_port"
                type="number"
                min="1"
                max="65535"
              />
            </label>
          </div>

          <div class="two-col">
            <label>
              SMTP-логин
              <input
                v-model="mailForm.smtp_user"
                type="text"
                autocomplete="off"
                placeholder="user@domain.ru"
              />
            </label>
            <label>
              SMTP-пароль
              <input
                v-model="mailForm.smtp_password"
                type="password"
                autocomplete="new-password"
                :placeholder="
                  mailSettings.has_password
                    ? 'Сохранён — оставьте пустым, чтобы не менять'
                    : 'Пароль приложения'
                "
              />
            </label>
          </div>

          <div class="two-col">
            <label>
              Email отправителя
              <input
                v-model="mailForm.from_email"
                type="email"
                placeholder="crm@domain.ru"
              />
            </label>
            <label>
              Имя отправителя
              <input
                v-model="mailForm.from_name"
                type="text"
                placeholder="Simple CRM"
              />
            </label>
          </div>

          <div class="checks-row">
            <label class="checkbox-row">
              <input v-model="mailForm.use_tls" type="checkbox" />
              STARTTLS
            </label>
            <label class="checkbox-row">
              <input v-model="mailForm.use_ssl" type="checkbox" />
              SSL
            </label>
          </div>

          <h4 class="form-section-title">Приём (IMAP)</h4>
          <div class="two-col">
            <label>
              IMAP-сервер
              <input
                v-model="mailForm.imap_host"
                type="text"
                placeholder="imap.yandex.ru"
              />
            </label>
            <label>
              IMAP-порт
              <input
                v-model.number="mailForm.imap_port"
                type="number"
                min="1"
                max="65535"
              />
            </label>
          </div>

          <div class="two-col">
            <label>
              IMAP-логин
              <input
                v-model="mailForm.imap_user"
                type="text"
                autocomplete="off"
                placeholder="user@domain.ru"
              />
            </label>
            <label>
              IMAP-пароль
              <input
                v-model="mailForm.imap_password"
                type="password"
                autocomplete="new-password"
                :placeholder="
                  mailSettings.has_imap_password
                    ? 'Сохранён — оставьте пустым, чтобы не менять'
                    : 'Пароль приложения'
                "
              />
            </label>
          </div>

          <div class="two-col">
            <label>
              Папка IMAP
              <input v-model="mailForm.imap_folder" type="text" placeholder="INBOX" />
            </label>
            <label class="checkbox-row" style="align-self: end; padding-bottom: 8px">
              <input v-model="mailForm.imap_use_ssl" type="checkbox" />
              IMAP SSL
            </label>
          </div>

          <p v-if="mailSettingsError" class="error-text">{{ mailSettingsError }}</p>
          <p v-if="mailSettingsNotice" class="ok-text">{{ mailSettingsNotice }}</p>

          <div class="inline-form">
            <button type="submit" class="btn" :disabled="mailSaving">
              {{ mailSaving ? "Сохранение…" : "Сохранить" }}
            </button>
            <button
              type="button"
              class="btn secondary"
              :disabled="mailTesting"
              @click="handleTestMail"
            >
              {{ mailTesting ? "Проверка…" : "Проверить подключение" }}
            </button>
            <button
              type="button"
              class="btn secondary"
              :disabled="mailSyncing || !mailSettings.imap_configured"
              @click="handleSyncMail"
            >
              {{ mailSyncing ? "Синхронизация…" : "Синхронизировать входящие" }}
            </button>
          </div>
        </form>
      </div>

      <!-- Mail Messages -->
      <div class="card">
        <div class="section-head">
          <h2>Почтовые сообщения ({{ mailMessages.length }})</h2>
          <div class="inline-form">
            <button
              type="button"
              class="btn secondary btn-sm"
              :disabled="mailMessagesLoading"
              @click="loadMailMessages"
            >
              {{ mailMessagesLoading ? "Обновление…" : "Обновить" }}
            </button>
            <button
              type="button"
              class="btn btn-sm"
              @click="openComposeModal"
            >
              Написать письмо
            </button>
          </div>
        </div>

        <p v-if="mailMessagesLoading && mailMessages.length === 0" class="muted">
          Загрузка писем…
        </p>
        <p v-else-if="mailMessages.length === 0" class="muted">
          Сообщений пока нет.
        </p>
        <div v-else class="items-list">
          <div
            v-for="msg in mailMessages"
            :key="msg.id"
            class="rule-block clickable-card"
            @click="viewingMessage = msg"
          >
            <div class="rule-header">
              <div class="item-title-row">
                <span
                  class="badge"
                  :class="msg.direction === 'inbound' ? 'on' : 'off'"
                >
                  {{ msg.direction === "inbound" ? "входящее" : "исходящее" }}
                </span>
                <strong>{{ msg.subject || "(без темы)" }}</strong>
              </div>
              <span class="muted">{{ formatDate(msg.created_at) }}</span>
            </div>
            <div class="rule-meta">
              <span v-if="msg.from_addr">От: {{ msg.from_addr }}</span>
              <span v-if="msg.to_addrs?.length">
                · Кому: {{ msg.to_addrs.join(", ") }}
              </span>
              <span v-if="msg.client_id">
                · Клиент: {{ clientNameById(msg.client_id) }}
              </span>
              <span v-if="msg.task_id"> · Задача #{{ msg.task_id }}</span>
            </div>
          </div>
        </div>
      </div>

      <!-- Mail Templates -->
      <div class="card">
        <div class="section-head">
          <div>
            <h2>Шаблоны писем ({{ mailTemplates.length }})</h2>
            <p class="hint">
              Поддерживаемые плейсхолдеры:
              <code v-for="ph in MAIL_PLACEHOLDERS" :key="ph" class="ph-code">{{ ph }}</code>
            </p>
          </div>
          <button
            type="button"
            class="btn btn-sm"
            @click="openCreateTemplateModal"
          >
            + Новый шаблон
          </button>
        </div>

        <p v-if="mailTemplates.length === 0" class="muted">
          Шаблонов писем пока нет.
        </p>
        <div v-else class="items-list">
          <div v-for="tpl in mailTemplates" :key="tpl.id" class="rule-block">
            <div class="rule-header">
              <div>
                <strong>{{ tpl.name }}</strong>
                <div class="rule-meta">
                  Тема: {{ tpl.subject_template || "—" }}
                </div>
              </div>
              <div class="rule-actions">
                <button
                  type="button"
                  class="link-btn"
                  @click="openEditTemplateModal(tpl)"
                >
                  Редактировать
                </button>
                <button
                  type="button"
                  class="link-btn danger"
                  @click="handleDeleteTemplate(tpl)"
                >
                  Удалить
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- View Message Modal (plain text) -->
      <div
        v-if="viewingMessage"
        class="overlay"
        @click.self="viewingMessage = null"
      >
        <div class="rule-modal wide-modal">
          <div class="rule-header">
            <h3>{{ viewingMessage.subject || "(без темы)" }}</h3>
            <button
              type="button"
              class="btn secondary btn-sm"
              @click="viewingMessage = null"
            >
              Закрыть
            </button>
          </div>
          <div class="rule-meta">
            <div>
              <strong>Направление:</strong>
              {{ viewingMessage.direction === "inbound" ? "Входящее" : "Исходящее" }}
            </div>
            <div v-if="viewingMessage.from_addr">
              <strong>От:</strong> {{ viewingMessage.from_addr }}
            </div>
            <div v-if="viewingMessage.to_addrs?.length">
              <strong>Кому:</strong> {{ viewingMessage.to_addrs.join(", ") }}
            </div>
            <div v-if="viewingMessage.cc_addrs?.length">
              <strong>Копия:</strong> {{ viewingMessage.cc_addrs.join(", ") }}
            </div>
            <div>
              <strong>Дата:</strong> {{ formatDate(viewingMessage.created_at) }}
            </div>
            <div v-if="viewingMessage.client_id">
              <strong>Клиент:</strong> {{ clientNameById(viewingMessage.client_id) }}
            </div>
            <div v-if="viewingMessage.task_id">
              <strong>Задача:</strong> #{{ viewingMessage.task_id }}
            </div>
          </div>
          <pre class="mail-body-pre">{{ viewingMessage.body || "(пусто)" }}</pre>
        </div>
      </div>

      <!-- Compose Mail Modal -->
      <div
        v-if="showComposeModal"
        class="overlay"
        @click.self="closeComposeModal"
      >
        <div class="rule-modal wide-modal">
          <h3>Написать письмо</h3>
          <form class="stack-form" @submit.prevent="handleSendMail">
            <div class="two-col">
              <label>
                Клиент (необязательно)
                <select v-model="composeForm.client_id" @change="onComposeClientChange">
                  <option value="">Без привязки</option>
                  <option v-for="c in clients" :key="c.id" :value="c.id">
                    {{ c.name }}{{ c.email ? ` (${c.email})` : "" }}
                  </option>
                </select>
              </label>

              <label>
                Задача (необязательно)
                <select v-model="composeForm.task_id">
                  <option value="">Без привязки</option>
                  <option v-for="t in tasks" :key="t.id" :value="t.id">
                    #{{ t.id }} — {{ t.title }}
                  </option>
                </select>
              </label>
            </div>

            <div v-if="mailTemplates.length > 0" class="inline-form">
              <select v-model="composeTemplateId" style="flex: 1">
                <option value="">Выбрать шаблон письма…</option>
                <option v-for="tpl in mailTemplates" :key="tpl.id" :value="tpl.id">
                  {{ tpl.name }}
                </option>
              </select>
              <button
                type="button"
                class="btn secondary btn-sm"
                :disabled="!composeTemplateId || renderingTemplate"
                @click="applyMailTemplate"
              >
                {{ renderingTemplate ? "Подстановка…" : "Подставить шаблон" }}
              </button>
            </div>

            <label>
              Кому (email, можно несколько через запятую) *
              <input
                v-model="composeForm.to_email"
                type="text"
                required
                placeholder="client@example.com"
              />
            </label>

            <label>
              Копия (CC, через запятую)
              <input
                v-model="composeForm.cc_emails"
                type="text"
                placeholder="manager@example.com"
              />
            </label>

            <label>
              Тема *
              <input
                v-model="composeForm.subject"
                type="text"
                required
                placeholder="Тема письма"
              />
            </label>

            <label>
              Текст письма *
              <textarea
                v-model="composeForm.body"
                rows="7"
                required
                placeholder="Введите текст письма…"
              ></textarea>
            </label>

            <p v-if="composeError" class="error-text">{{ composeError }}</p>

            <div class="inline-form">
              <button type="submit" class="btn" :disabled="sendingMail">
                {{ sendingMail ? "Отправка…" : "Отправить" }}
              </button>
              <button
                type="button"
                class="btn secondary"
                :disabled="sendingMail"
                @click="closeComposeModal"
              >
                Отмена
              </button>
            </div>
          </form>
        </div>
      </div>

      <!-- Create / Edit Template Modal -->
      <div
        v-if="showTemplateModal"
        class="overlay"
        @click.self="closeTemplateModal"
      >
        <div class="rule-modal wide-modal">
          <h3>
            {{ editingTemplateId ? "Редактировать шаблон" : "Новый шаблон письма" }}
          </h3>
          <form class="stack-form" @submit.prevent="submitTemplateForm">
            <label>
              Название *
              <input v-model="templateForm.name" type="text" required />
            </label>
            <label>
              Тема письма
              <input
                v-model="templateForm.subject_template"
                type="text"
                placeholder="Например: Коммерческое предложение для {client_name}"
              />
            </label>
            <label>
              Текст письма
              <textarea
                v-model="templateForm.body_template"
                rows="8"
                placeholder="Здравствуйте, {client_name}!"
              ></textarea>
            </label>

            <p v-if="templateFormError" class="error-text">
              {{ templateFormError }}
            </p>

            <div class="inline-form">
              <button type="submit" class="btn" :disabled="templateSaving">
                {{
                  templateSaving
                    ? "Сохранение…"
                    : editingTemplateId
                      ? "Сохранить"
                      : "Создать"
                }}
              </button>
              <button
                type="button"
                class="btn secondary"
                :disabled="templateSaving"
                @click="closeTemplateModal"
              >
                Отмена
              </button>
            </div>
          </form>
        </div>
      </div>
    </section>

    <!-- ================================================================ -->
    <!-- TAB 6: API & AGENTS                                              -->
    <!-- ================================================================ -->
    <section v-if="activeTab === 'api'" class="tab-stack">
      <!-- Agent Tokens -->
      <div class="card">
        <div class="section-head">
          <div>
            <h2>Токены агента ({{ agentTokens.length }})</h2>
            <p class="hint">
              Используются внешними интеграциями и ИИ-агентами для работы с
              <code>/api/v1/*</code> через
              <code>Authorization: Bearer &lt;token&gt;</code> или
              <code>X-API-Key</code>.
            </p>
          </div>
          <button
            type="button"
            class="btn secondary btn-sm"
            :disabled="agentLoading"
            @click="loadApiTab"
          >
            Обновить
          </button>
        </div>

        <div v-if="createdAgentToken" class="token-reveal">
          <strong>Скопируйте токен сейчас — повторно он не отобразится:</strong>
          <code class="token-value">{{ createdAgentToken }}</code>
          <div class="inline-form">
            <button
              type="button"
              class="btn secondary btn-sm"
              @click="copyAgentToken"
            >
              {{ tokenCopied ? "Скопировано" : "Копировать" }}
            </button>
            <button
              type="button"
              class="link-btn"
              @click="createdAgentToken = ''"
            >
              Скрыть
            </button>
          </div>
        </div>

        <p v-if="agentTokens.length === 0" class="muted">
          Активных токенов агента пока нет.
        </p>
        <div v-else class="items-list">
          <div v-for="tok in agentTokens" :key="tok.id" class="rule-block">
            <div class="rule-header">
              <div class="item-title-row">
                <strong>{{ tok.name }}</strong>
                <code class="key-tag">{{ tok.token_prefix }}…</code>
                <span
                  v-for="sc in tok.scopes"
                  :key="sc"
                  class="chip"
                >
                  {{ sc }}
                </span>
              </div>
              <button
                type="button"
                class="link-btn danger"
                @click="handleRevokeToken(tok)"
              >
                Отозвать
              </button>
            </div>
            <div class="rule-meta">
              Актор: {{ userNameById(tok.actor_user_id) }}
              · создан: {{ formatDate(tok.created_at) }}
              <span v-if="tok.expires_at">
                · действует до: {{ formatDate(tok.expires_at) }}
              </span>
              <span v-if="tok.last_used_at">
                · последний запрос: {{ formatDate(tok.last_used_at) }}
              </span>
            </div>
          </div>
        </div>

        <h3 class="form-section-title">Создать токен</h3>
        <form class="stack-form" @submit.prevent="handleCreateAgentToken">
          <div class="two-col">
            <label>
              Название токена *
              <input
                v-model="tokenForm.name"
                type="text"
                maxlength="200"
                required
                placeholder="Например: Внешний агент обработки заявок"
              />
            </label>
            <label>
              Срок действия (дней)
              <input
                v-model.number="tokenForm.expires_days"
                type="number"
                min="1"
                max="3650"
                required
              />
            </label>
          </div>

          <div class="two-col">
            <label>
              Действовать от имени пользователя
              <select v-model="tokenForm.actor_user_id">
                <option value="">Текущий администратор</option>
                <option v-for="u in users" :key="u.id" :value="u.id">
                  {{ u.full_name }}
                </option>
              </select>
            </label>
            <div>
              <span class="field-label">Права доступа (scopes)</span>
              <div class="checks-row" style="margin-top: 6px">
                <label class="checkbox-row">
                  <input
                    v-model="tokenForm.scope_read"
                    type="checkbox"
                  />
                  read (чтение)
                </label>
                <label class="checkbox-row">
                  <input
                    v-model="tokenForm.scope_write"
                    type="checkbox"
                  />
                  write (изменение)
                </label>
              </div>
            </div>
          </div>

          <p v-if="tokenFormError" class="error-text">{{ tokenFormError }}</p>

          <div class="inline-form">
            <button type="submit" class="btn" :disabled="tokenCreating">
              {{ tokenCreating ? "Создание…" : "Создать токен" }}
            </button>
          </div>
        </form>
      </div>

      <!-- Agent Triggers -->
      <div class="card">
        <div class="section-head">
          <div>
            <h2>Триггеры агента ({{ agentTriggers.length }})</h2>
            <p class="hint">
              Поставляют задания в очередь <code>/api/v1/jobs/claim</code> при наступлении события или по интервалу.
            </p>
          </div>
          <button
            type="button"
            class="btn btn-sm"
            @click="openCreateTriggerModal"
          >
            + Добавить триггер
          </button>
        </div>

        <p v-if="agentTriggers.length === 0" class="muted">
          Триггеров агента пока нет.
        </p>
        <div v-else class="items-list">
          <div v-for="tr in agentTriggers" :key="tr.id" class="rule-block">
            <div class="rule-header">
              <div class="item-title-row">
                <strong>{{ tr.name }}</strong>
                <span class="kind-badge">{{ eventLabel(tr.event) }}</span>
                <span class="badge" :class="tr.enabled ? 'on' : 'off'">
                  {{ tr.enabled ? "вкл" : "выкл" }}
                </span>
              </div>
              <div class="rule-actions">
                <button
                  type="button"
                  class="link-btn"
                  @click="openEditTriggerModal(tr)"
                >
                  Редактировать
                </button>
                <button
                  type="button"
                  class="link-btn"
                  @click="handleToggleTrigger(tr)"
                >
                  {{ tr.enabled ? "Выкл" : "Вкл" }}
                </button>
                <button
                  type="button"
                  class="link-btn danger"
                  @click="handleDeleteTrigger(tr)"
                >
                  Удалить
                </button>
              </div>
            </div>
            <div class="rule-meta">
              <span v-if="tr.event === 'schedule'">
                Интервал: каждые {{ tr.interval_minutes || 60 }} мин
              </span>
              <span
                v-else-if="
                  tr.event === 'task_inactive' || tr.event === 'client_inactive'
                "
              >
                Неактивность: {{ tr.inactivity_days || 7 }} дн.
              </span>
              <span v-if="tr.condition_source_id">
                · Источник: {{ sourceNameById(tr.condition_source_id) }}
              </span>
              <span v-if="tr.condition_funnel_id">
                · Воронка: {{ funnelNameById(tr.condition_funnel_id) }}
              </span>
              <span v-if="tr.last_run_at">
                · последний запуск: {{ formatDate(tr.last_run_at) }}
              </span>
            </div>
            <p v-if="tr.prompt" class="item-desc">{{ tr.prompt }}</p>
          </div>
        </div>
      </div>

      <!-- Agent Jobs Log -->
      <div class="card">
        <div class="section-head">
          <h2>Журнал заданий агента ({{ agentJobs.length }})</h2>
          <button
            type="button"
            class="btn secondary btn-sm"
            :disabled="agentJobsLoading"
            @click="loadAgentJobs"
          >
            {{ agentJobsLoading ? "Обновление…" : "Обновить" }}
          </button>
        </div>

        <p v-if="agentJobs.length === 0" class="muted">
          Заданий агента пока нет.
        </p>
        <div v-else class="items-list">
          <div v-for="job in agentJobs" :key="job.id" class="rule-block">
            <div class="rule-header">
              <div class="item-title-row">
                <strong>#{{ job.id }}</strong>
                <span class="kind-badge">{{ eventLabel(job.event) }}</span>
                <span class="badge" :class="jobStatusClass(job.status)">
                  {{ job.status }}
                </span>
                <span v-if="job.rule_id" class="muted">
                  {{ triggerNameById(job.rule_id) }}
                </span>
              </div>
              <span class="muted">{{ formatDate(job.created_at) }}</span>
            </div>

            <div class="rule-meta">
              <span v-if="job.leased_by">Взято токеном #{{ job.leased_by }}</span>
              <span v-if="job.lease_until">
                · аренда до {{ formatDate(job.lease_until) }}
              </span>
            </div>

            <details class="json-details">
              <summary>Payload / Результат (JSON)</summary>
              <div class="json-grid">
                <div>
                  <div class="api-example-label">Payload</div>
                  <pre class="api-code">{{ formatJson(job.payload) }}</pre>
                </div>
                <div v-if="job.result !== null && job.result !== undefined">
                  <div class="api-example-label">Result</div>
                  <pre class="api-code">{{ formatJson(job.result) }}</pre>
                </div>
              </div>
            </details>
          </div>
        </div>
      </div>

      <!-- Curl Examples -->
      <div class="card">
        <h2>Примеры curl для /api/v1</h2>
        <p class="hint">
          Базовый URL: <code>{{ apiBaseUrl }}/api/v1</code>. Подставьте созданный токен вместо
          <code>YOUR_TOKEN</code>.
        </p>
        <pre class="api-code">{{ curlExamples }}</pre>
      </div>

      <!-- Create / Edit Agent Trigger Modal -->
      <div
        v-if="showTriggerModal"
        class="overlay"
        @click.self="closeTriggerModal"
      >
        <div class="rule-modal wide-modal">
          <h3>
            {{ editingTriggerId ? "Редактировать триггер агента" : "Новый триггер агента" }}
          </h3>
          <form class="stack-form" @submit.prevent="submitTriggerForm">
            <label>
              Название *
              <input
                v-model="triggerForm.name"
                type="text"
                maxlength="200"
                required
                placeholder="Например: Новые заявки для агента"
              />
            </label>

            <label class="checkbox-row">
              <input v-model="triggerForm.enabled" type="checkbox" />
              Триггер включён
            </label>

            <div class="two-col">
              <label>
                Событие *
                <select v-model="triggerForm.event" required>
                  <option
                    v-for="ev in WORKFLOW_EVENTS"
                    :key="ev.value"
                    :value="ev.value"
                  >
                    {{ ev.label }}
                  </option>
                </select>
              </label>

              <label v-if="triggerForm.event === 'schedule'">
                Интервал (минуты) *
                <input
                  v-model.number="triggerForm.interval_minutes"
                  type="number"
                  min="1"
                  max="525600"
                  required
                />
              </label>

              <label
                v-else-if="
                  triggerForm.event === 'task_inactive' ||
                  triggerForm.event === 'client_inactive'
                "
              >
                Дней без активности *
                <input
                  v-model.number="triggerForm.inactivity_days"
                  type="number"
                  min="1"
                  max="3650"
                  required
                />
              </label>
            </div>

            <div class="two-col">
              <label>
                Источник (необязательно)
                <select v-model="triggerForm.condition_source_id">
                  <option value="">Любой источник</option>
                  <option v-for="s in sources" :key="s.id" :value="s.id">
                    {{ s.name }}
                  </option>
                </select>
              </label>

              <label>
                Воронка (необязательно)
                <select v-model="triggerForm.condition_funnel_id">
                  <option value="">Любая воронка</option>
                  <option v-for="f in funnels" :key="f.id" :value="f.id">
                    {{ f.name }}
                  </option>
                </select>
              </label>
            </div>

            <div class="two-col">
              <label>
                Клиент (необязательно)
                <select v-model="triggerForm.condition_client_id">
                  <option value="">Все клиенты</option>
                  <option v-for="c in clients" :key="c.id" :value="c.id">
                    {{ c.name }}
                  </option>
                </select>
              </label>

              <label v-if="triggerForm.event === 'order_analyzed'">
                Минимальная оценка ИИ (0–100)
                <input
                  v-model="triggerForm.minimum_score"
                  type="number"
                  min="0"
                  max="100"
                  placeholder="Например: 60"
                />
              </label>
            </div>

            <div v-if="triggerForm.event === 'stage_changed'" class="two-col">
              <label>
                Из стадии (необязательно)
                <select v-model="triggerForm.watch_from_stage_id">
                  <option value="">Любая</option>
                  <option v-for="s in stages" :key="s.id" :value="s.id">
                    {{ stageFullName(s) }}
                  </option>
                </select>
              </label>
              <label>
                В стадию (необязательно)
                <select v-model="triggerForm.watch_to_stage_id">
                  <option value="">Любая</option>
                  <option v-for="s in stages" :key="s.id" :value="s.id">
                    {{ stageFullName(s) }}
                  </option>
                </select>
              </label>
            </div>

            <label>
              Инструкция / prompt для агента (необязательно)
              <textarea
                v-model="triggerForm.prompt"
                rows="4"
                placeholder="Опишите, что агент должен сделать при срабатывании триггера…"
              ></textarea>
            </label>

            <p v-if="triggerFormError" class="error-text">
              {{ triggerFormError }}
            </p>

            <div class="inline-form">
              <button type="submit" class="btn" :disabled="triggerSaving">
                {{
                  triggerSaving
                    ? "Сохранение…"
                    : editingTriggerId
                      ? "Сохранить"
                      : "Создать триггер"
                }}
              </button>
              <button
                type="button"
                class="btn secondary"
                :disabled="triggerSaving"
                @click="closeTriggerModal"
              >
                Отмена
              </button>
            </div>
          </form>
        </div>
      </div>
    </section>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import ChannelConnectionsPanel from "../components/ChannelConnectionsPanel.vue";
import {
  createSource,
  deleteSource,
  getAiSettings,
  listSourcePresets,
  listSources,
  saveAiSettings,
  syncSource,
  testAiSettings,
  updateSource,
} from "../api/sources";
import {
  createAgentToken,
  createAgentTrigger,
  createAutomation,
  createMailTemplate,
  deleteAgentToken,
  deleteAgentTrigger,
  deleteAutomation,
  deleteMailTemplate,
  getMailSettings,
  listAgentJobs,
  listAgentTokens,
  listAgentTriggers,
  listAutomations,
  listMailMessages,
  listMailTemplates,
  renderMailTemplate,
  saveMailSettings,
  sendMail,
  syncMail,
  testMailSettings,
  updateAgentTrigger,
  updateAutomation,
  updateMailTemplate,
} from "../api/integrations";
import { listFunnels } from "../api/funnels";
import { listStages } from "../api/stages";
import { listClients } from "../api/clients";
import { listTasks, listUsers } from "../api/tasks";

const route = useRoute();
const router = useRouter();

const tabs = [
  { id: "sources", label: "Источники" },
  { id: "ai", label: "ИИ" },
  { id: "channels", label: "Каналы" },
  { id: "automations", label: "Автоматизации" },
  { id: "mail", label: "Почта" },
  { id: "api", label: "API и агенты" },
];

const channelProviders = [
  { id: "kwork", label: "Kwork" },
  { id: "telegram", label: "Telegram" },
  { id: "max", label: "MAX" },
  { id: "vk", label: "ВКонтакте" },
  { id: "fl", label: "FL.ru" },
  { id: "workspace", label: "Workspace" },
];

const WORKFLOW_EVENTS = [
  { value: "order_received", label: "Новая заявка (order_received)" },
  { value: "order_analyzed", label: "Заявка оценена ИИ (order_analyzed)" },
  { value: "order_converted", label: "Заявка переведена в задачу (order_converted)" },
  { value: "task_created", label: "Задача создана (task_created)" },
  { value: "stage_changed", label: "Смена стадии задачи (stage_changed)" },
  { value: "task_completed", label: "Задача завершена (task_completed)" },
  { value: "task_inactive", label: "Нет активности по задаче (task_inactive)" },
  { value: "client_inactive", label: "Нет активности по клиенту (client_inactive)" },
  { value: "mail_received", label: "Входящее письмо (mail_received)" },
  { value: "message_received", label: "Входящее сообщение в канале (message_received)" },
  { value: "schedule", label: "По расписанию (schedule)" },
];

const WEEKDAYS = [
  "Понедельник",
  "Вторник",
  "Среда",
  "Четверг",
  "Пятница",
  "Суббота",
  "Воскресенье",
];

const MAIL_PLACEHOLDERS = [
  "{client_name}",
  "{client_company}",
  "{company_name}",
  "{client_email}",
  "{client_phone}",
  "{notes}",
  "{task_title}",
  "{task_id}",
  "{task_description}",
  "{source_stage}",
  "{funnel_name}",
  "{amount}",
  "{order_title}",
  "{order_id}",
  "{order_url}",
  "{user_name}",
  "{date}",
];

const activeTab = ref("sources");
const activeProvider = ref("kwork");
const globalNotice = ref("");
const globalError = ref("");

// Shared reference data
const funnels = ref([]);
const stages = ref([]);
const clients = ref([]);
const users = ref([]);
const tasks = ref([]);
let refsLoaded = false;

// --- Sources state ---
const sourcePresets = ref([]);
const sources = ref([]);
const sourcesLoading = ref(false);
const syncingSourceId = ref(null);
const busySourceId = ref(null);
const showSourceModal = ref(false);
const editingSourceId = ref(null);
const editingSourceKind = ref("");
const sourceSaving = ref(false);
const sourceFormError = ref("");
const sourceForm = ref(emptySourceForm());

// --- AI state ---
const aiSettings = ref({
  base_url: "",
  model: "",
  enabled: true,
  api_key_configured: false,
  configured: false,
  presets: [],
});
const aiForm = ref({
  base_url: "",
  model: "",
  api_key: "",
  enabled: true,
});
const aiSaving = ref(false);
const aiTesting = ref(false);
const aiError = ref("");
const aiNotice = ref("");

// --- Automations state ---
const automations = ref([]);
const automationsLoading = ref(false);
const busyAutomationId = ref(null);
const showAutomationModal = ref(false);
const editingAutomationId = ref(null);
const autoSaving = ref(false);
const autoFormError = ref("");
const autoForm = ref(emptyAutomationForm());

// --- Mail state ---
const mailSettings = ref({
  configured: false,
  imap_configured: false,
  has_password: false,
  has_imap_password: false,
});
const mailForm = ref(emptyMailForm());
const mailSaving = ref(false);
const mailTesting = ref(false);
const mailSyncing = ref(false);
const mailSettingsError = ref("");
const mailSettingsNotice = ref("");

const mailMessages = ref([]);
const mailMessagesLoading = ref(false);
const viewingMessage = ref(null);

const showComposeModal = ref(false);
const composeForm = ref(emptyComposeForm());
const composeTemplateId = ref("");
const renderingTemplate = ref(false);
const sendingMail = ref(false);
const composeError = ref("");

const mailTemplates = ref([]);
const showTemplateModal = ref(false);
const editingTemplateId = ref(null);
const templateForm = ref(emptyTemplateForm());
const templateSaving = ref(false);
const templateFormError = ref("");

// --- API & Agents state ---
const agentTokens = ref([]);
const agentTriggers = ref([]);
const agentJobs = ref([]);
const agentLoading = ref(false);
const agentJobsLoading = ref(false);

const createdAgentToken = ref("");
const tokenCopied = ref(false);
const tokenCreating = ref(false);
const tokenFormError = ref("");
const tokenForm = ref({
  name: "",
  expires_days: 90,
  actor_user_id: "",
  scope_read: true,
  scope_write: false,
});

const showTriggerModal = ref(false);
const editingTriggerId = ref(null);
const triggerSaving = ref(false);
const triggerFormError = ref("");
const triggerForm = ref(emptyTriggerForm());

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function extractError(err, fallback = "Произошла ошибка") {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail) && detail.length > 0) {
    return detail.map((d) => d?.msg || String(d)).join("; ");
  }
  return err?.message || fallback;
}

function safeExternalUrl(raw) {
  if (!raw || typeof raw !== "string") return "";
  const trimmed = raw.trim();
  if (!trimmed) return "";
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return parsed.href;
    }
  } catch {
    return "";
  }
  return "";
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

function formatInterval(seconds) {
  const s = Number(seconds) || 90;
  if (s < 60) return `${s} сек`;
  const mins = s / 60;
  if (mins === Math.floor(mins)) {
    return mins === 60 ? "1 ч" : `${mins} мин`;
  }
  return `${mins.toFixed(1)} мин`;
}

function formatJson(val) {
  try {
    return JSON.stringify(val ?? {}, null, 2);
  } catch {
    return String(val ?? "");
  }
}

function sourceKindLabel(kind) {
  const map = { rss: "RSS", telegram: "Telegram", max: "MAX", kwork: "Kwork" };
  return map[kind] || kind;
}

function sourceUrlPlaceholder(kind) {
  if (kind === "telegram") return "@channel_name или https://t.me/channel_name";
  if (kind === "max") return "ID чата MAX";
  if (kind === "kwork") return "https://kwork.ru/projects";
  return "https://example.com/rss.xml";
}

function eventLabel(ev) {
  const found = WORKFLOW_EVENTS.find((e) => e.value === ev);
  return found ? found.label.split(" (")[0] : ev;
}

function funnelNameById(id) {
  if (!id) return "";
  const f = funnels.value.find((x) => x.id === Number(id));
  return f ? f.name : `#${id}`;
}

function stageFullName(stage) {
  if (!stage) return "";
  const fname = stage.funnel_id ? funnelNameById(stage.funnel_id) : "";
  return fname ? `${fname} → ${stage.name}` : stage.name;
}

function stageNameById(id) {
  if (!id) return "";
  const s = stages.value.find((x) => x.id === Number(id));
  return s ? stageFullName(s) : `#${id}`;
}

function clientNameById(id) {
  if (!id) return "";
  const c = clients.value.find((x) => x.id === Number(id));
  return c ? c.name : `#${id}`;
}

function userNameById(id) {
  if (!id) return "—";
  const u = users.value.find((x) => x.id === Number(id));
  return u ? u.full_name : `#${id}`;
}

function sourceNameById(id) {
  if (!id) return "";
  const s = sources.value.find((x) => x.id === Number(id));
  return s ? s.name : `#${id}`;
}

function triggerNameById(id) {
  if (!id) return "";
  const tr = agentTriggers.value.find((x) => x.id === Number(id));
  return tr ? tr.name : `триггер #${id}`;
}

function jobStatusClass(status) {
  if (status === "done" || status === "completed") return "on";
  if (status === "failed") return "err";
  return "off";
}

function parseOptionalInt(v) {
  if (v === "" || v === null || v === undefined) return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

// ---------------------------------------------------------------------------
// Computed helpers
// ---------------------------------------------------------------------------

const conditionFunnelStages = computed(() => {
  const fid = parseOptionalInt(autoForm.value.condition_funnel_id);
  if (!fid) return stages.value;
  return stages.value.filter((s) => s.funnel_id === fid);
});

const targetFunnelStages = computed(() => {
  const fid = parseOptionalInt(autoForm.value.target_funnel_id);
  if (!fid) return stages.value;
  return stages.value.filter((s) => s.funnel_id === fid);
});

const apiBaseUrl = computed(() =>
  typeof window !== "undefined" ? window.location.origin : ""
);

const curlExamples = computed(() => {
  const base = `${apiBaseUrl.value}/api/v1`;
  return `# Список задач
curl -s -H "Authorization: Bearer YOUR_TOKEN" \\
  "${base}/tasks"

# Список клиентов
curl -s -H "Authorization: Bearer YOUR_TOKEN" \\
  "${base}/clients"

# Список заявок
curl -s -H "Authorization: Bearer YOUR_TOKEN" \\
  "${base}/orders"

# Приём внешней заявки (intake)
curl -s -X POST -H "Authorization: Bearer YOUR_TOKEN" \\
  -H "Content-Type: application/json" \\
  -d '{"title": "Разработка сайта", "description": "Нужен корпоративный сайт", "client": {"name": "Иван"}}' \\
  "${base}/intake"

# Забрать следующее задание агента
curl -s -X POST -H "Authorization: Bearer YOUR_TOKEN" \\
  "${base}/jobs/claim"

# Завершить задание агента
curl -s -X POST -H "Authorization: Bearer YOUR_TOKEN" \\
  -H "Content-Type: application/json" \\
  -d '{"lease_token": "LEASE_TOKEN", "status": "done", "result": {"ok": true}}' \\
  "${base}/jobs/1/complete"

# Отправить письмо через CRM
curl -s -X POST -H "Authorization: Bearer YOUR_TOKEN" \\
  -H "Content-Type: application/json" \\
  -d '{"to_email": "client@example.com", "subject": "Статус проекта", "body": "Здравствуйте!"}' \\
  "${base}/mail/send"`;
});

// ---------------------------------------------------------------------------
// Reference data & Tab switching
// ---------------------------------------------------------------------------

async function ensureRefs() {
  if (refsLoaded) return;
  try {
    const [fList, sList, cList, uList, srcList] = await Promise.all([
      listFunnels().catch(() => []),
      listStages().catch(() => []),
      listClients().catch(() => []),
      listUsers().catch(() => []),
      sources.value.length ? Promise.resolve(sources.value) : listSources().catch(() => []),
    ]);
    funnels.value = fList;
    stages.value = sList;
    clients.value = cList;
    users.value = uList;
    if (!sources.value.length) sources.value = srcList;
    refsLoaded = true;
  } catch {
    // non-fatal
  }
}

function selectTab(tabId) {
  activeTab.value = tabId;
  globalError.value = "";
  globalNotice.value = "";
  if (route.query.tab !== tabId) {
    router.replace({ query: { ...route.query, tab: tabId } }).catch(() => {});
  }
  loadActiveTab();
}

async function loadActiveTab() {
  if (activeTab.value === "sources") {
    await loadSourcesTab();
  } else if (activeTab.value === "ai") {
    await loadAiTab();
  } else if (activeTab.value === "automations") {
    await Promise.all([ensureRefs(), loadAutomationsTab()]);
  } else if (activeTab.value === "mail") {
    await Promise.all([ensureRefs(), loadMailTab()]);
  } else if (activeTab.value === "api") {
    await Promise.all([ensureRefs(), loadApiTab()]);
  }
}

// ---------------------------------------------------------------------------
// TAB 1: SOURCES
// ---------------------------------------------------------------------------

function emptySourceForm() {
  return {
    kind: "rss",
    name: "",
    url: "",
    max_offers: 8,
    sync_interval_minutes: 1.5,
    include_keywords: "",
    exclude_keywords: "",
    enabled: true,
  };
}

function hasSourceUrl(url) {
  const norm = String(url || "").trim().toLowerCase();
  if (!norm) return false;
  return sources.value.some((s) => String(s.url || "").trim().toLowerCase() === norm);
}

async function loadSourcesTab() {
  sourcesLoading.value = true;
  try {
    const [presets, list] = await Promise.all([
      listSourcePresets().catch(() => []),
      listSources(),
    ]);
    sourcePresets.value = presets;
    sources.value = list;
  } catch (err) {
    globalError.value = extractError(err, "Не удалось загрузить источники");
  } finally {
    sourcesLoading.value = false;
  }
}

function openCreateSourceModal() {
  editingSourceId.value = null;
  editingSourceKind.value = "";
  sourceForm.value = emptySourceForm();
  sourceFormError.value = "";
  showSourceModal.value = true;
}

function openSourceFromPreset(preset) {
  editingSourceId.value = null;
  editingSourceKind.value = "";
  sourceForm.value = {
    kind: preset.kind || "rss",
    name: preset.name || "",
    url: preset.url || "",
    max_offers: 8,
    sync_interval_minutes: 1.5,
    include_keywords: preset.include_keywords || "",
    exclude_keywords: preset.exclude_keywords || "",
    enabled: true,
  };
  sourceFormError.value = "";
  showSourceModal.value = true;
}

function openEditSourceModal(source) {
  editingSourceId.value = source.id;
  editingSourceKind.value = source.kind;
  sourceForm.value = {
    kind: source.kind,
    name: source.name || "",
    url: source.url || "",
    max_offers: source.max_offers ?? 8,
    sync_interval_minutes: Math.max(
      0.5,
      Math.round(((source.sync_interval_seconds || 90) / 60) * 10) / 10
    ),
    include_keywords: source.include_keywords || "",
    exclude_keywords: source.exclude_keywords || "",
    enabled: Boolean(source.enabled),
  };
  sourceFormError.value = "";
  showSourceModal.value = true;
}

function closeSourceModal() {
  showSourceModal.value = false;
  editingSourceId.value = null;
  editingSourceKind.value = "";
  sourceFormError.value = "";
}

async function submitSourceForm() {
  sourceSaving.value = true;
  sourceFormError.value = "";
  const seconds = Math.min(
    3600,
    Math.max(30, Math.round((Number(sourceForm.value.sync_interval_minutes) || 1.5) * 60))
  );
  const payload = {
    name: sourceForm.value.name.trim(),
    url: sourceForm.value.url.trim(),
    enabled: Boolean(sourceForm.value.enabled),
    include_keywords: sourceForm.value.include_keywords || "",
    exclude_keywords: sourceForm.value.exclude_keywords || "",
    max_offers: Number(sourceForm.value.max_offers) || 8,
    sync_interval_seconds: seconds,
  };
  if (editingSourceKind.value !== "kwork") {
    payload.kind = sourceForm.value.kind;
  }

  try {
    if (editingSourceId.value) {
      await updateSource(editingSourceId.value, payload);
      globalNotice.value = "Источник обновлён";
    } else {
      await createSource(payload);
      globalNotice.value = "Источник создан";
    }
    closeSourceModal();
    await loadSourcesTab();
  } catch (err) {
    sourceFormError.value = extractError(err, "Не удалось сохранить источник");
  } finally {
    sourceSaving.value = false;
  }
}

async function handleSyncSource(source) {
  syncingSourceId.value = source.id;
  globalError.value = "";
  globalNotice.value = "";
  try {
    const res = await syncSource(source.id);
    globalNotice.value = `«${source.name}»: загружено ${res.imported ?? 0}, отфильтровано ${res.rejected ?? 0}`;
    await loadSourcesTab();
  } catch (err) {
    globalError.value = extractError(err, "Ошибка синхронизации источника");
    await loadSourcesTab();
  } finally {
    syncingSourceId.value = null;
  }
}

async function handleToggleSource(source) {
  busySourceId.value = source.id;
  globalError.value = "";
  try {
    await updateSource(source.id, { enabled: !source.enabled });
    await loadSourcesTab();
  } catch (err) {
    globalError.value = extractError(err, "Не удалось изменить статус источника");
  } finally {
    busySourceId.value = null;
  }
}

async function handleDeleteSource(source) {
  if (!window.confirm(`Удалить источник «${source.name}»?`)) return;
  busySourceId.value = source.id;
  globalError.value = "";
  try {
    await deleteSource(source.id);
    globalNotice.value = `Источник «${source.name}» удалён`;
    await loadSourcesTab();
  } catch (err) {
    globalError.value = extractError(err, "Не удалось удалить источник");
  } finally {
    busySourceId.value = null;
  }
}

// ---------------------------------------------------------------------------
// TAB 2: AI
// ---------------------------------------------------------------------------

async function loadAiTab() {
  aiError.value = "";
  aiNotice.value = "";
  try {
    const data = await getAiSettings();
    aiSettings.value = data;
    aiForm.value = {
      base_url: data.base_url || data.default_base_url || "",
      model: data.model || "",
      api_key: "",
      enabled: data.enabled !== false,
    };
  } catch (err) {
    aiError.value = extractError(err, "Не удалось загрузить настройки ИИ");
  }
}

async function handleSaveAi() {
  aiSaving.value = true;
  aiError.value = "";
  aiNotice.value = "";
  try {
    const data = await saveAiSettings({
      base_url: aiForm.value.base_url.trim(),
      model: aiForm.value.model.trim(),
      api_key: aiForm.value.api_key.trim(),
      enabled: Boolean(aiForm.value.enabled),
    });
    aiSettings.value = data;
    aiForm.value.api_key = "";
    aiNotice.value = "Настройки ИИ сохранены";
  } catch (err) {
    aiError.value = extractError(err, "Не удалось сохранить настройки ИИ");
  } finally {
    aiSaving.value = false;
  }
}

async function handleTestAi() {
  aiTesting.value = true;
  aiError.value = "";
  aiNotice.value = "";
  try {
    const res = await testAiSettings();
    aiNotice.value = `Подключение успешно: ${res.model} (${res.base_url})`;
  } catch (err) {
    aiError.value = extractError(err, "Проверка подключения к ИИ не удалась");
  } finally {
    aiTesting.value = false;
  }
}

// ---------------------------------------------------------------------------
// TAB 4: AUTOMATIONS
// ---------------------------------------------------------------------------

function emptyAutomationForm() {
  return {
    name: "",
    workflow_key: "",
    enabled: true,
    event: "order_received",
    schedule_interval: "daily",
    schedule_time: "09:00",
    schedule_weekday: 0,
    inactivity_days: 7,
    condition_source_id: "",
    minimum_score: "",
    condition_funnel_id: "",
    condition_client_id: "",
    condition_no_tasks: false,
    condition_no_stage_task: false,
    condition_stage_id: "",
    watch_from_stage_id: "",
    watch_to_stage_id: "",
    active_task_only: false,
    require_result: false,
    action_type: "create_task",
    target_funnel_id: "",
    target_stage_id: "",
    move_scope: "client_stage",
    move_from_stage_id: "",
    move_from_stage_ids: [],
    email_to_template: "{client_email}",
    title_template: "",
    description_template: "",
    creator_id: "",
    assignee_ids: [],
    observer_ids: [],
    assign_source_assignees: false,
    due_offset_days: "",
  };
}

function automationActionLabel(actionType) {
  const map = {
    convert_order: "Конвертировать заявку",
    create_task: "Создать задачу",
    move_tasks: "Переместить задачи",
    send_email: "Отправить письмо",
  };
  return map[actionType] || actionType;
}

function automationSummary(rule) {
  const parts = [`Событие: ${eventLabel(rule.event)}`];
  if (rule.event === "schedule") {
    const interval = rule.schedule_interval === "weekly" ? "еженедельно" : "ежедневно";
    parts.push(`${interval} в ${rule.schedule_time || "09:00"}`);
  }
  if (rule.event === "stage_changed" && rule.watch_to_stage_id) {
    const from = rule.watch_from_stage_id ? `${stageNameById(rule.watch_from_stage_id)} → ` : "";
    parts.push(`${from}${stageNameById(rule.watch_to_stage_id)}`);
  }
  if (rule.event === "task_inactive" || rule.event === "client_inactive") {
    parts.push(`неактивность ${rule.inactivity_days || 7} дн.`);
  }
  if (rule.condition_source_id) {
    parts.push(`источник: ${sourceNameById(rule.condition_source_id)}`);
  }
  if (rule.minimum_score != null) {
    parts.push(`оценка ≥ ${rule.minimum_score}`);
  }
  parts.push(`Действие: ${automationActionLabel(rule.action_type || "create_task")}`);
  if (rule.action_type === "create_task" && rule.title_template) {
    parts.push(`«${rule.title_template}»`);
  } else if (rule.action_type === "send_email") {
    parts.push(`«${rule.title_template || ""}» → ${rule.email_to_template || "{client_email}"}`);
  } else if (rule.action_type === "move_tasks" && rule.target_stage_id) {
    parts.push(`→ ${stageNameById(rule.target_stage_id)}`);
  }
  return parts.join(" · ");
}

async function loadAutomationsTab() {
  automationsLoading.value = true;
  try {
    automations.value = await listAutomations();
  } catch (err) {
    globalError.value = extractError(err, "Не удалось загрузить автоматизации");
  } finally {
    automationsLoading.value = false;
  }
}

function onAutomationEventChange() {
  if (
    autoForm.value.action_type === "convert_order" &&
    autoForm.value.event !== "order_received" &&
    autoForm.value.event !== "order_analyzed"
  ) {
    autoForm.value.action_type = "create_task";
  }
}

function openCreateAutomationModal() {
  editingAutomationId.value = null;
  autoForm.value = emptyAutomationForm();
  autoFormError.value = "";
  showAutomationModal.value = true;
}

function openEditAutomationModal(rule) {
  editingAutomationId.value = rule.id;
  autoForm.value = {
    name: rule.name || "",
    workflow_key: rule.workflow_key || "",
    enabled: rule.enabled !== false,
    event: rule.event || "order_received",
    schedule_interval: rule.schedule_interval || "daily",
    schedule_time: rule.schedule_time || "09:00",
    schedule_weekday: rule.schedule_weekday ?? 0,
    inactivity_days: rule.inactivity_days ?? 7,
    condition_source_id: rule.condition_source_id ?? "",
    minimum_score: rule.minimum_score ?? "",
    condition_funnel_id: rule.condition_funnel_id ?? "",
    condition_client_id: rule.condition_client_id ?? "",
    condition_no_tasks: Boolean(rule.condition_no_tasks),
    condition_no_stage_task: Boolean(rule.condition_no_stage_task),
    condition_stage_id: rule.condition_stage_id ?? "",
    watch_from_stage_id: rule.watch_from_stage_id ?? "",
    watch_to_stage_id: rule.watch_to_stage_id ?? "",
    active_task_only: Boolean(rule.active_task_only),
    require_result: Boolean(rule.require_result),
    action_type: rule.action_type || "create_task",
    target_funnel_id: rule.target_funnel_id ?? "",
    target_stage_id: rule.target_stage_id ?? "",
    move_scope: rule.move_scope || "client_stage",
    move_from_stage_id:
      rule.move_from_stage_id ?? rule.move_from_stage_ids?.[0] ?? "",
    move_from_stage_ids: Array.isArray(rule.move_from_stage_ids)
      ? [...rule.move_from_stage_ids]
      : [],
    email_to_template: rule.email_to_template || "",
    title_template: rule.title_template || "",
    description_template: rule.description_template || "",
    creator_id: rule.creator_id ?? "",
    assignee_ids: Array.isArray(rule.assignee_ids) ? [...rule.assignee_ids] : [],
    observer_ids: Array.isArray(rule.observer_ids) ? [...rule.observer_ids] : [],
    assign_source_assignees: Boolean(rule.assign_source_assignees),
    due_offset_days: rule.due_offset_days ?? "",
  };
  autoFormError.value = "";
  showAutomationModal.value = true;
}

function closeAutomationModal() {
  showAutomationModal.value = false;
  editingAutomationId.value = null;
  autoFormError.value = "";
}

function buildWorkflowPayloadFromForm(f) {
  const moveFromStageId =
    f.action_type === "move_tasks" ? parseOptionalInt(f.move_from_stage_id) : null;
  const existingMoveFromIds = (f.move_from_stage_ids || [])
    .map(Number)
    .filter(Number.isFinite);
  const moveFromStageIds =
    f.action_type !== "move_tasks" || moveFromStageId === null
      ? []
      : existingMoveFromIds.length > 1 &&
          existingMoveFromIds[0] === moveFromStageId
        ? existingMoveFromIds
        : [moveFromStageId];

  return {
    name: f.name.trim(),
    event: f.event,
    workflow_key: f.workflow_key?.trim() || null,
    enabled: Boolean(f.enabled),
    condition_source_id: parseOptionalInt(f.condition_source_id),
    minimum_score: parseOptionalInt(f.minimum_score),
    condition_funnel_id: parseOptionalInt(f.condition_funnel_id),
    condition_stage_id: f.condition_no_stage_task
      ? parseOptionalInt(f.condition_stage_id)
      : null,
    condition_stage_ids: [],
    watch_from_stage_id:
      f.event === "stage_changed" ? parseOptionalInt(f.watch_from_stage_id) : null,
    watch_to_stage_id:
      f.event === "stage_changed" ? parseOptionalInt(f.watch_to_stage_id) : null,
    active_task_only: Boolean(f.active_task_only),
    require_result: Boolean(f.require_result),
    condition_client_id: parseOptionalInt(f.condition_client_id),
    condition_no_tasks: Boolean(f.condition_no_tasks),
    condition_no_stage_task: Boolean(f.condition_no_stage_task),
    action_type: f.action_type,
    target_funnel_id: parseOptionalInt(f.target_funnel_id),
    target_stage_id: parseOptionalInt(f.target_stage_id),
    move_from_stage_id: moveFromStageId,
    move_from_stage_ids: moveFromStageIds,
    move_scope: f.move_scope || "client_stage",
    email_to_template: f.email_to_template || "",
    title_template: f.title_template || "",
    description_template: f.description_template || "",
    assign_source_assignees: Boolean(f.assign_source_assignees),
    creator_id: parseOptionalInt(f.creator_id),
    assignee_ids: (f.assignee_ids || []).map(Number).filter(Number.isFinite),
    observer_ids: (f.observer_ids || []).map(Number).filter(Number.isFinite),
    due_offset_days: parseOptionalInt(f.due_offset_days),
    schedule_interval: f.event === "schedule" ? f.schedule_interval || "daily" : null,
    schedule_time: f.schedule_time || "09:00",
    schedule_weekday: Number(f.schedule_weekday) || 0,
    inactivity_days: Math.max(1, Number(f.inactivity_days) || 7),
  };
}

async function submitAutomationForm() {
  autoSaving.value = true;
  autoFormError.value = "";
  const payload = buildWorkflowPayloadFromForm(autoForm.value);
  try {
    if (editingAutomationId.value) {
      await updateAutomation(editingAutomationId.value, payload);
      globalNotice.value = "Правило обновлено";
    } else {
      await createAutomation(payload);
      globalNotice.value = "Правило создано";
    }
    closeAutomationModal();
    await loadAutomationsTab();
  } catch (err) {
    autoFormError.value = extractError(err, "Не удалось сохранить правило");
  } finally {
    autoSaving.value = false;
  }
}

async function handleToggleAutomation(rule) {
  busyAutomationId.value = rule.id;
  globalError.value = "";
  try {
    const { id, kind, last_run_at, created_at, ...rest } = rule;
    await updateAutomation(rule.id, { ...rest, enabled: !rule.enabled });
    await loadAutomationsTab();
  } catch (err) {
    globalError.value = extractError(err, "Не удалось переключить правило");
  } finally {
    busyAutomationId.value = null;
  }
}

async function handleDeleteAutomation(rule) {
  if (!window.confirm(`Удалить правило «${rule.name}»?`)) return;
  busyAutomationId.value = rule.id;
  globalError.value = "";
  try {
    await deleteAutomation(rule.id);
    globalNotice.value = `Правило «${rule.name}» удалено`;
    await loadAutomationsTab();
  } catch (err) {
    globalError.value = extractError(err, "Не удалось удалить правило");
  } finally {
    busyAutomationId.value = null;
  }
}

// ---------------------------------------------------------------------------
// TAB 5: MAIL
// ---------------------------------------------------------------------------

function emptyMailForm() {
  return {
    smtp_host: "",
    smtp_port: 587,
    smtp_user: "",
    smtp_password: "",
    from_email: "",
    from_name: "Simple CRM",
    use_tls: true,
    use_ssl: false,
    imap_host: "",
    imap_port: 993,
    imap_user: "",
    imap_password: "",
    imap_use_ssl: true,
    imap_folder: "INBOX",
  };
}

function emptyComposeForm() {
  return {
    client_id: "",
    task_id: "",
    to_email: "",
    cc_emails: "",
    subject: "",
    body: "",
  };
}

function emptyTemplateForm() {
  return {
    name: "",
    subject_template: "",
    body_template: "",
  };
}

async function loadMailTab() {
  mailSettingsError.value = "";
  try {
    const [settings, templates] = await Promise.all([
      getMailSettings(),
      listMailTemplates().catch(() => []),
    ]);
    mailSettings.value = settings;
    mailForm.value = {
      smtp_host: settings.smtp_host || "",
      smtp_port: settings.smtp_port || 587,
      smtp_user: settings.smtp_user || "",
      smtp_password: "",
      from_email: settings.from_email || "",
      from_name: settings.from_name || "Simple CRM",
      use_tls: Boolean(settings.use_tls),
      use_ssl: Boolean(settings.use_ssl),
      imap_host: settings.imap_host || "",
      imap_port: settings.imap_port || 993,
      imap_user: settings.imap_user || "",
      imap_password: "",
      imap_use_ssl: Boolean(settings.imap_use_ssl),
      imap_folder: settings.imap_folder || "INBOX",
    };
    mailTemplates.value = templates;
  } catch (err) {
    mailSettingsError.value = extractError(err, "Не удалось загрузить настройки почты");
  }
  await loadMailMessages();
}

async function loadMailMessages() {
  mailMessagesLoading.value = true;
  try {
    mailMessages.value = await listMailMessages({ limit: 100 });
  } catch (err) {
    globalError.value = extractError(err, "Не удалось загрузить сообщения");
  } finally {
    mailMessagesLoading.value = false;
  }
}

async function handleSaveMailSettings() {
  mailSaving.value = true;
  mailSettingsError.value = "";
  mailSettingsNotice.value = "";
  try {
    const payload = { ...mailForm.value };
    if (!payload.smtp_password) delete payload.smtp_password;
    if (!payload.imap_password) delete payload.imap_password;
    const saved = await saveMailSettings(payload);
    mailSettings.value = saved;
    mailForm.value.smtp_password = "";
    mailForm.value.imap_password = "";
    mailSettingsNotice.value = "Настройки почты сохранены";
  } catch (err) {
    mailSettingsError.value = extractError(err, "Не удалось сохранить настройки почты");
  } finally {
    mailSaving.value = false;
  }
}

async function handleTestMail() {
  mailTesting.value = true;
  mailSettingsError.value = "";
  mailSettingsNotice.value = "";
  try {
    const res = await testMailSettings();
    const details = [];
    if (res.smtp?.configured) {
      details.push(`SMTP: ${res.smtp.ok ? "OK" : "Ошибка"} (${res.smtp.detail})`);
    }
    if (res.imap?.configured) {
      details.push(`IMAP: ${res.imap.ok ? "OK" : "Ошибка"} (${res.imap.detail})`);
    }
    if (res.ok) {
      mailSettingsNotice.value = details.join(" · ") || "Подключение успешно";
    } else {
      mailSettingsError.value = details.join(" · ") || "Проверка не пройдена";
    }
  } catch (err) {
    mailSettingsError.value = extractError(err, "Не удалось проверить почту");
  } finally {
    mailTesting.value = false;
  }
}

async function handleSyncMail() {
  mailSyncing.value = true;
  mailSettingsError.value = "";
  mailSettingsNotice.value = "";
  try {
    const res = await syncMail();
    mailSettingsNotice.value = `Загружено входящих писем: ${res.imported ?? 0}`;
    await loadMailMessages();
  } catch (err) {
    mailSettingsError.value = extractError(err, "Ошибка синхронизации IMAP");
  } finally {
    mailSyncing.value = false;
  }
}

async function openComposeModal() {
  composeForm.value = emptyComposeForm();
  composeTemplateId.value = "";
  composeError.value = "";
  showComposeModal.value = true;
  if (tasks.value.length === 0) {
    tasks.value = await listTasks().catch(() => []);
  }
}

function closeComposeModal() {
  showComposeModal.value = false;
  composeError.value = "";
}

function onComposeClientChange() {
  const cid = parseOptionalInt(composeForm.value.client_id);
  if (!cid || composeForm.value.to_email.trim()) return;
  const c = clients.value.find((x) => x.id === cid);
  if (c?.email) {
    composeForm.value.to_email = c.email;
  }
}

async function applyMailTemplate() {
  if (!composeTemplateId.value) return;
  renderingTemplate.value = true;
  composeError.value = "";
  try {
    const res = await renderMailTemplate(Number(composeTemplateId.value), {
      client_id: parseOptionalInt(composeForm.value.client_id),
      task_id: parseOptionalInt(composeForm.value.task_id),
    });
    if (res.subject) composeForm.value.subject = res.subject;
    if (res.body) composeForm.value.body = res.body;
  } catch (err) {
    composeError.value = extractError(err, "Не удалось применить шаблон");
  } finally {
    renderingTemplate.value = false;
  }
}

async function handleSendMail() {
  sendingMail.value = true;
  composeError.value = "";
  const toList = composeForm.value.to_email
    .split(/[;,]/)
    .map((x) => x.trim())
    .filter(Boolean);
  const ccList = composeForm.value.cc_emails
    .split(/[;,]/)
    .map((x) => x.trim())
    .filter(Boolean);

  try {
    await sendMail({
      to_emails: toList,
      cc_emails: ccList,
      subject: composeForm.value.subject.trim(),
      body: composeForm.value.body,
      client_id: parseOptionalInt(composeForm.value.client_id),
      task_id: parseOptionalInt(composeForm.value.task_id),
    });
    closeComposeModal();
    globalNotice.value = "Письмо отправлено";
    await loadMailMessages();
  } catch (err) {
    composeError.value = extractError(err, "Не удалось отправить письмо");
  } finally {
    sendingMail.value = false;
  }
}

function openCreateTemplateModal() {
  editingTemplateId.value = null;
  templateForm.value = emptyTemplateForm();
  templateFormError.value = "";
  showTemplateModal.value = true;
}

function openEditTemplateModal(tpl) {
  editingTemplateId.value = tpl.id;
  templateForm.value = {
    name: tpl.name || "",
    subject_template: tpl.subject_template || "",
    body_template: tpl.body_template || "",
  };
  templateFormError.value = "";
  showTemplateModal.value = true;
}

function closeTemplateModal() {
  showTemplateModal.value = false;
  editingTemplateId.value = null;
  templateFormError.value = "";
}

async function submitTemplateForm() {
  templateSaving.value = true;
  templateFormError.value = "";
  const payload = {
    name: templateForm.value.name.trim(),
    subject_template: templateForm.value.subject_template || "",
    body_template: templateForm.value.body_template || "",
  };
  try {
    if (editingTemplateId.value) {
      await updateMailTemplate(editingTemplateId.value, payload);
      globalNotice.value = "Шаблон обновлён";
    } else {
      await createMailTemplate(payload);
      globalNotice.value = "Шаблон создан";
    }
    closeTemplateModal();
    mailTemplates.value = await listMailTemplates();
  } catch (err) {
    templateFormError.value = extractError(err, "Не удалось сохранить шаблон");
  } finally {
    templateSaving.value = false;
  }
}

async function handleDeleteTemplate(tpl) {
  if (!window.confirm(`Удалить шаблон «${tpl.name}»?`)) return;
  try {
    await deleteMailTemplate(tpl.id);
    globalNotice.value = `Шаблон «${tpl.name}» удалён`;
    mailTemplates.value = await listMailTemplates();
  } catch (err) {
    globalError.value = extractError(err, "Не удалось удалить шаблон");
  }
}

// ---------------------------------------------------------------------------
// TAB 6: API & AGENTS
// ---------------------------------------------------------------------------

function emptyTriggerForm() {
  return {
    name: "",
    event: "order_received",
    enabled: true,
    interval_minutes: 60,
    inactivity_days: 7,
    condition_source_id: "",
    condition_funnel_id: "",
    condition_client_id: "",
    minimum_score: "",
    watch_from_stage_id: "",
    watch_to_stage_id: "",
    prompt: "",
  };
}

async function loadApiTab() {
  agentLoading.value = true;
  try {
    const [toks, trigs, jobs] = await Promise.all([
      listAgentTokens(),
      listAgentTriggers(),
      listAgentJobs({ limit: 100 }),
    ]);
    agentTokens.value = toks;
    agentTriggers.value = trigs;
    agentJobs.value = jobs;
  } catch (err) {
    globalError.value = extractError(err, "Не удалось загрузить данные API и агентов");
  } finally {
    agentLoading.value = false;
  }
}

async function loadAgentJobs() {
  agentJobsLoading.value = true;
  try {
    agentJobs.value = await listAgentJobs({ limit: 100 });
  } catch (err) {
    globalError.value = extractError(err, "Не удалось обновить журнал заданий");
  } finally {
    agentJobsLoading.value = false;
  }
}

async function handleCreateAgentToken() {
  tokenFormError.value = "";
  const scopes = [];
  if (tokenForm.value.scope_read) scopes.push("read");
  if (tokenForm.value.scope_write) scopes.push("write");
  if (scopes.length === 0) {
    tokenFormError.value = "Выберите хотя бы одно право доступа (read или write)";
    return;
  }
  tokenCreating.value = true;
  try {
    const res = await createAgentToken({
      name: tokenForm.value.name.trim(),
      scopes,
      expires_days: Math.max(1, Number(tokenForm.value.expires_days) || 90),
      actor_user_id: parseOptionalInt(tokenForm.value.actor_user_id),
    });
    createdAgentToken.value = res.token || "";
    tokenCopied.value = false;
    tokenForm.value = {
      name: "",
      expires_days: 90,
      actor_user_id: "",
      scope_read: true,
      scope_write: false,
    };
    agentTokens.value = await listAgentTokens();
  } catch (err) {
    tokenFormError.value = extractError(err, "Не удалось создать токен");
  } finally {
    tokenCreating.value = false;
  }
}

async function copyAgentToken() {
  if (!createdAgentToken.value) return;
  try {
    await navigator.clipboard.writeText(createdAgentToken.value);
    tokenCopied.value = true;
  } catch {
    tokenCopied.value = false;
  }
}

async function handleRevokeToken(tok) {
  if (!window.confirm(`Отозвать токен «${tok.name}»?`)) return;
  try {
    await deleteAgentToken(tok.id);
    globalNotice.value = `Токен «${tok.name}» отозван`;
    agentTokens.value = await listAgentTokens();
  } catch (err) {
    globalError.value = extractError(err, "Не удалось отозвать токен");
  }
}

function openCreateTriggerModal() {
  editingTriggerId.value = null;
  triggerForm.value = emptyTriggerForm();
  triggerFormError.value = "";
  showTriggerModal.value = true;
}

function openEditTriggerModal(tr) {
  editingTriggerId.value = tr.id;
  triggerForm.value = {
    name: tr.name || "",
    event: tr.event || "order_received",
    enabled: tr.enabled !== false,
    interval_minutes: tr.interval_minutes ?? 60,
    inactivity_days: tr.inactivity_days ?? 7,
    condition_source_id: tr.condition_source_id ?? "",
    condition_funnel_id: tr.condition_funnel_id ?? "",
    condition_client_id: tr.condition_client_id ?? "",
    minimum_score: tr.minimum_score ?? "",
    watch_from_stage_id: tr.watch_from_stage_id ?? "",
    watch_to_stage_id: tr.watch_to_stage_id ?? "",
    prompt: tr.prompt || "",
  };
  triggerFormError.value = "";
  showTriggerModal.value = true;
}

function closeTriggerModal() {
  showTriggerModal.value = false;
  editingTriggerId.value = null;
  triggerFormError.value = "";
}

async function submitTriggerForm() {
  triggerSaving.value = true;
  triggerFormError.value = "";
  const f = triggerForm.value;
  const payload = {
    name: f.name.trim(),
    event: f.event,
    enabled: Boolean(f.enabled),
    interval_minutes: Math.max(1, Number(f.interval_minutes) || 60),
    inactivity_days: Math.max(1, Number(f.inactivity_days) || 7),
    condition_source_id: parseOptionalInt(f.condition_source_id),
    condition_funnel_id: parseOptionalInt(f.condition_funnel_id),
    condition_client_id: parseOptionalInt(f.condition_client_id),
    minimum_score: parseOptionalInt(f.minimum_score),
    watch_from_stage_id:
      f.event === "stage_changed" ? parseOptionalInt(f.watch_from_stage_id) : null,
    watch_to_stage_id:
      f.event === "stage_changed" ? parseOptionalInt(f.watch_to_stage_id) : null,
    prompt: f.prompt || "",
  };
  try {
    if (editingTriggerId.value) {
      await updateAgentTrigger(editingTriggerId.value, payload);
      globalNotice.value = "Триггер обновлён";
    } else {
      await createAgentTrigger(payload);
      globalNotice.value = "Триггер создан";
    }
    closeTriggerModal();
    agentTriggers.value = await listAgentTriggers();
  } catch (err) {
    triggerFormError.value = extractError(err, "Не удалось сохранить триггер");
  } finally {
    triggerSaving.value = false;
  }
}

async function handleToggleTrigger(tr) {
  try {
    const { id, kind, last_run_at, created_at, ...rest } = tr;
    await updateAgentTrigger(tr.id, { ...rest, enabled: !tr.enabled });
    agentTriggers.value = await listAgentTriggers();
  } catch (err) {
    globalError.value = extractError(err, "Не удалось переключить триггер");
  }
}

async function handleDeleteTrigger(tr) {
  if (!window.confirm(`Удалить триггер «${tr.name}»?`)) return;
  try {
    await deleteAgentTrigger(tr.id);
    globalNotice.value = `Триггер «${tr.name}» удалён`;
    agentTriggers.value = await listAgentTriggers();
  } catch (err) {
    globalError.value = extractError(err, "Не удалось удалить триггер");
  }
}

onMounted(() => {
  const initialTab = String(route.query.tab || "");
  if (tabs.some((t) => t.id === initialTab)) {
    activeTab.value = initialTab;
  }
  loadActiveTab();
});
</script>

<style scoped>
.integrations-page {
  max-width: 1060px;
  margin: 0 auto;
  padding: 20px 24px 40px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.page-header {
  display: flex;
  align-items: center;
  gap: 16px;
}

.back-link {
  color: var(--primary);
  font-size: 13px;
  text-decoration: none;
}

h1 {
  font-size: 20px;
  margin: 0;
}

h2 {
  font-size: 15px;
  margin: 0;
}

h3 {
  font-size: 14px;
  margin: 0;
}

.admin-nav {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.nav-tab {
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--text-muted);
  padding: 7px 12px;
  border-radius: 16px;
  font-size: 13px;
  font-weight: 600;
}

.nav-tab.active {
  background: var(--primary);
  border-color: var(--primary);
  color: white;
}

.sub-nav {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.sub-tab {
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--text);
  padding: 6px 12px;
  border-radius: 6px;
  font-size: 13px;
  font-weight: 500;
}

.sub-tab.active {
  border-color: var(--primary);
  color: var(--primary);
  background: #e9f2ff;
}

.tab-stack {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 20px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.section-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  flex-wrap: wrap;
}

.hint {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--text-muted);
}

.hint code,
.ph-code {
  background: var(--bg);
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 11px;
  margin-right: 4px;
  display: inline-block;
}

.muted {
  color: var(--text-muted);
  font-size: 12px;
}

.ok-text {
  color: #00875a;
  font-size: 13px;
  margin: 0;
}

.banner {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  padding: 10px 14px;
  border-radius: 6px;
  font-size: 13px;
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
  border: none;
  background: transparent;
  color: inherit;
  font-size: 16px;
  line-height: 1;
  padding: 0 4px;
}

.presets-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
  gap: 12px;
}

.preset-card {
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.item-head,
.rule-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.item-title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.item-meta,
.rule-meta {
  font-size: 12px;
  color: var(--text-muted);
  word-break: break-word;
}

.item-desc {
  margin: 0;
  font-size: 12px;
  color: var(--text);
  white-space: pre-wrap;
}

.kv-line {
  font-size: 12px;
  color: var(--text);
}

.kv-label {
  color: var(--text-muted);
  margin-right: 4px;
}

.ext-link {
  color: var(--primary);
  text-decoration: none;
}

.ext-link:hover {
  text-decoration: underline;
}

.items-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.rule-block {
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.clickable-card {
  cursor: pointer;
}

.clickable-card:hover {
  border-color: var(--primary);
}

.rule-actions {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
}

.link-btn {
  border: none;
  background: transparent;
  color: var(--primary);
  font-size: 12px;
  padding: 0;
}

.link-btn.danger {
  color: var(--danger);
}

.link-btn:hover {
  text-decoration: underline;
}

.link-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
  text-decoration: none;
}

.kind-badge {
  background: #deebff;
  color: #0747a6;
  font-size: 11px;
  font-weight: 600;
  padding: 1px 7px;
  border-radius: 4px;
}

.key-tag {
  background: var(--bg);
  border: 1px solid var(--border);
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 4px;
}

.badge {
  font-size: 10px;
  padding: 1px 7px;
  border-radius: 8px;
  text-transform: uppercase;
  font-weight: 600;
}

.badge.on {
  background: #e3fcef;
  color: #006644;
}

.badge.off {
  background: #f4f5f7;
  color: #6b778c;
}

.badge.err {
  background: #ffebe6;
  color: #bf2600;
}

.status-pill {
  font-size: 12px;
  font-weight: 600;
  padding: 4px 10px;
  border-radius: 12px;
}

.pill-ok {
  background: #e3fcef;
  color: #006644;
}

.pill-muted {
  background: var(--bg);
  color: var(--text-muted);
}

.inline-error-box {
  background: #ffebe6;
  color: #bf2600;
  border-radius: 4px;
  padding: 6px 10px;
  font-size: 12px;
}

.inline-form {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}

.btn-sm {
  padding: 5px 10px;
  font-size: 12px;
}

.stack-form {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.stack-form label,
.field-label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  font-weight: 600;
  color: var(--text-muted);
}

.stack-form input,
.stack-form select,
.stack-form textarea,
.inline-form select {
  padding: 7px 10px;
  border: 1px solid var(--border);
  border-radius: 6px;
  font-size: 13px;
  font-family: inherit;
  color: var(--text);
  background: var(--surface);
}

.stack-form .checkbox-row {
  flex-direction: row;
  align-items: center;
  gap: 8px;
  font-weight: 500;
  color: var(--text);
}

.two-col {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 10px;
}

.three-col {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 10px;
}

.checks-row {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
}

.multi {
  min-height: 90px;
}

.form-section-title {
  margin: 8px 0 0;
  font-size: 13px;
  font-weight: 700;
  color: var(--text);
}

.preset-chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.chip {
  display: inline-flex;
  align-items: center;
  background: var(--bg);
  border: 1px solid var(--border);
  padding: 2px 9px;
  border-radius: 12px;
  font-size: 12px;
}

.chip-btn {
  color: var(--text);
}

.chip-btn.active {
  background: var(--primary);
  border-color: var(--primary);
  color: #fff;
}

.token-reveal {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  border: 1px solid #abf5d1;
  border-radius: 6px;
  background: #e3fcef;
}

.token-value {
  word-break: break-all;
  font-size: 12px;
  background: var(--surface);
  padding: 6px 8px;
  border-radius: 4px;
  border: 1px solid var(--border);
}

.mail-body-pre {
  margin: 0;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--bg);
  white-space: pre-wrap;
  word-break: break-word;
  font-family: inherit;
  font-size: 13px;
  max-height: 420px;
  overflow-y: auto;
}

.json-details {
  font-size: 12px;
}

.json-details summary {
  cursor: pointer;
  color: var(--primary);
  user-select: none;
}

.json-grid {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 8px;
}

.api-example-label {
  font-size: 11px;
  font-weight: 600;
  text-transform: uppercase;
  color: var(--text-muted);
  margin-bottom: 4px;
}

.api-code {
  margin: 0;
  padding: 10px 12px;
  border-radius: 6px;
  background: #172b4d;
  color: #ebecf0;
  font-size: 12px;
  line-height: 1.45;
  overflow-x: auto;
  white-space: pre-wrap;
  word-break: break-word;
}

.overlay {
  position: fixed;
  inset: 0;
  background: rgba(9, 30, 66, 0.54);
  display: flex;
  align-items: flex-start;
  justify-content: center;
  z-index: 50;
  padding: 24px;
  overflow-y: auto;
}

.rule-modal {
  background: var(--surface);
  border-radius: 10px;
  padding: 24px;
  width: min(560px, 100%);
  margin: 24px 0;
  display: flex;
  flex-direction: column;
  gap: 12px;
  box-shadow: 0 8px 24px rgba(9, 30, 66, 0.18);
}

.rule-modal.wide-modal {
  width: min(680px, 100%);
}
</style>
