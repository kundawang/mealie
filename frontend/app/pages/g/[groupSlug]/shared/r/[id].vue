<template>
  <div>
    <client-only>
      <RecipePage
        v-if="recipe"
        v-model="recipe"
      />
      <div
        v-else-if="loadError"
        class="d-flex flex-column align-center justify-center text-center px-4"
        style="min-height: 60vh; padding-top: 48px; padding-bottom: 48px;"
      >
        <v-icon
          size="64"
          color="medium-emphasis"
        >
          {{ $globals.icons.alertCircle }}
        </v-icon>
        <h2 class="text-h5 font-weight-bold mt-4 mb-2">
          {{ $t("recipe-share.link-unavailable-title") }}
        </h2>
        <p class="text-medium-emphasis mb-6" style="max-width: 440px;">
          {{ $t("recipe-share.link-unavailable-message") }}
        </p>
        <BaseButton
          :to="'/'"
          class="mt-2"
        >
          {{ $t("recipe-share.back-to-home") }}
        </BaseButton>
      </div>
    </client-only>
  </div>
</template>

<script setup lang="ts">
import RecipePage from "~/components/Domain/Recipe/RecipePage/RecipePage.vue";
import { usePublicApi } from "~/composables/api/api-client";

definePageMeta({
  layout: "basic",
});

const route = useRoute();
const recipeId = route.params.id as string;
const api = usePublicApi();

const title = ref(route.meta?.title as string ?? "");
useSeoMeta({
  title,
});

// A share link yields either the recipe or one identical unavailable state for
// every failure (unknown token, expired, revoked, or open-limit reached), so
// anonymous visitors never learn which group/household the link belonged to.
const loadError = ref(false);

const { data: recipe } = await useAsyncData("recipe", async () => {
  const { data, error } = await api.shared.getShared(recipeId);

  if (error) {
    console.error("error loading recipe -> ", error);
    loadError.value = true;
    return null;
  }

  if (data) {
    title.value = data?.name || "";
  }

  return data;
});
</script>
