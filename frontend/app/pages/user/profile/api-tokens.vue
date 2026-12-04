<template>
  <v-container class="narrow-container">
    <BasePageTitle divider>
      <template #header>
        <v-img
          width="100%"
          max-height="200px"
          max-width="200px"
          src="/svgs/manage-api-tokens.svg"
        />
      </template>
      <template #title>
        {{ $t("settings.token.api-tokens") }}
      </template>
      {{ $t('settings.token.you-have-token-count', user.tokens!.length) }}
    </BasePageTitle>
    <section class="d-flex justify-center">
      <v-card
        class="mt-4 pa-4"
        width="100%"
        flat
      >
        <v-card-title class="px-0">
          {{ $t("settings.token.create-an-api-token") }}
        </v-card-title>
        <v-card-text class="px-0">
          <v-form
            ref="domNewTokenForm"
            @submit.prevent
          >
            <v-text-field
              v-model="name"
              :label="$t('settings.token.token-name')"
            />

            <template v-if="createdToken == ''">
              <v-divider class="my-4" />
              <div class="text-subtitle-2 mb-1">
                {{ $t("settings.token.scopes.title") }}
              </div>
              <p class="text-body-2 text-medium-emphasis mb-3">
                {{ $t("settings.token.scopes.hint") }}
              </p>
              <div class="d-flex flex-column">
                <v-checkbox
                  v-for="scope in selectableScopes"
                  :key="scope.key"
                  :model-value="selectedScopes.includes(scope.key)"
                  :aria-label="scopeLabel(scope.key)"
                  hide-details
                  density="compact"
                  color="primary"
                  class="my-0 py-0"
                  @update:model-value="toggleScope(scope.key, !!$event)"
                >
                  <template #label>
                    <span class="font-weight-medium">{{ scopeLabel(scope.key) }}</span>
                    <span class="text-body-2 text-medium-emphasis d-block">
                      {{ scopeDescription(scope) }}
                    </span>
                  </template>
                </v-checkbox>
              </div>
            </template>
          </v-form>

          <template v-if="createdToken != ''">
            <v-textarea
              v-model="createdToken"
              class="mb-0 pb-0"
              :label="$t('settings.token.api-token')"
              readonly
              rows="3"
            />
            <p>
              {{
                $t(
                  "settings.token.copy-this-token-for-use-with-an-external-application-this-token-will-not-be-viewable-again",
                )
              }}
            </p>
          </template>
        </v-card-text>
        <v-card-actions class="px-0">
          <BaseButton
            v-if="createdToken"
            cancel
            @click="resetCreate()"
          >
            {{ $t('general.close') }}
          </BaseButton>
          <v-spacer />
          <AppButtonCopy
            v-if="createdToken"
            :icon="false"
            color="info"
            :copy-text="createdToken"
          />
          <BaseButton
            v-else
            key="generate-button"
            :disabled="name == ''"
            @click="createToken(name)"
          >
            {{ $t('settings.token.generate') }}
          </BaseButton>
        </v-card-actions>
      </v-card>
    </section>
    <BaseCardSectionTitle
      class="mt-10"
      :title="$t('settings.token.active-tokens')"
    />
    <section class="d-flex flex-column">
      <v-list>
        <div
          v-for="(token, index) in user.tokens"
          :key="index"
        >
          <v-list-item>
            <v-list-item-title>
              {{ token.name }}
            </v-list-item-title>
            <v-list-item-subtitle>
              <div>
                {{ $t('general.created-on-date', [$d(new Date(token.createdAt!))]) }}
              </div>
              <div class="d-flex flex-wrap mt-1">
                <v-chip
                  v-for="scope in tokenScopes(token)"
                  :key="scope"
                  size="small"
                  :color="scope === FULL_ACCESS ? 'success' : 'primary'"
                  variant="tonal"
                  class="me-1 mb-1"
                >
                  {{ scopeLabel(scope) }}
                </v-chip>
              </div>
            </v-list-item-subtitle>
            <template #append>
              <BaseButton
                delete
                small
                @click="deleteToken(token.id)"
              />
            </template>
          </v-list-item>
          <v-divider class="mx-2 my-2" />
        </div>
      </v-list>
    </section>
  </v-container>
</template>

<script setup lang="ts">
import { useUserApi } from "~/composables/api";
import type { ApiTokenScopeOut, LongLiveTokenOut } from "~/lib/api/types/user";
import type { VForm } from "~/types/auto-forms";

definePageMeta({
  middleware: ["auth", "advanced-only"],
});

const i18n = useI18n();
const auth = useMealieAuth();

useSeoMeta({
  title: i18n.t("settings.token.api-tokens"),
});

const FULL_ACCESS = "*";

const user = computed(() => {
  return auth.user.value;
});

const api = useUserApi();

const domNewTokenForm = ref<VForm | null>(null);

const createdToken = ref("");
const name = ref("");
const loading = ref(false);
const selectedScopes = ref<string[]>([]);
const scopeCatalog = ref<ApiTokenScopeOut[]>([]);

const selectableScopes = computed(() => scopeCatalog.value.filter((scope) => scope.group !== "administration"));

const catalogLabels = computed(() => Object.fromEntries(scopeCatalog.value.map((scope) => [scope.key, scope.label])));
const catalogDescriptions = computed(() =>
  Object.fromEntries(scopeCatalog.value.map((scope) => [scope.key, scope.description])),
);

function scopeI18nKey(key: string, suffix = ""): string {
  return `settings.token.scopes.${key.replace(":", "-")}${suffix ? `-${suffix}` : ""}`;
}

function scopeLabel(key: string): string {
  if (key === FULL_ACCESS) {
    return i18n.t("settings.token.scopes.full-access");
  }
  const keyPath = scopeI18nKey(key);
  if (i18n.te(keyPath)) {
    return i18n.t(keyPath);
  }
  return catalogLabels.value[key] ?? key;
}

function scopeDescription(scope: ApiTokenScopeOut): string {
  const keyPath = scopeI18nKey(scope.key, "desc");
  if (i18n.te(keyPath)) {
    return i18n.t(keyPath);
  }
  return catalogDescriptions.value[scope.key] ?? scope.description;
}

function tokenScopes(token: LongLiveTokenOut): string[] {
  return token.scopes?.length ? token.scopes : [FULL_ACCESS];
}

function toggleScope(key: string, checked: boolean) {
  if (checked) {
    if (!selectedScopes.value.includes(key)) {
      selectedScopes.value = [...selectedScopes.value, key];
    }
  } else {
    selectedScopes.value = selectedScopes.value.filter((scope) => scope !== key);
  }
}

onMounted(async () => {
  const { data } = await api.users.getApiTokenScopes();
  if (data) {
    scopeCatalog.value = data;
  }
});

function resetCreate() {
  createdToken.value = "";
  loading.value = false;
  name.value = "";
  selectedScopes.value = [];
  auth.getSession();
}

async function createToken(tokenName: string) {
  if (loading.value) {
    resetCreate();
    return;
  }

  loading.value = true;

  if (!domNewTokenForm.value?.validate()) {
    loading.value = false;
    return;
  }

  const { data } = await api.users.createAPIToken({
    name: tokenName,
    scopes: selectedScopes.value,
  });

  if (data) {
    createdToken.value = data.token;
  } else {
    loading.value = false;
  }
}

async function deleteToken(id: number) {
  const { data } = await api.users.deleteAPIToken(id);
  auth.getSession();
  return data;
}
</script>
