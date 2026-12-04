import { BaseAPI } from "../../base/base-clients";
import { route } from "../../base";
import type { RecipeDraft, RecipeOut } from "~/lib/api/types/recipe";
import type { ApiRequestInstance } from "~/lib/api/types/non-generated";

const prefix = "/api";
const baseRoute = `${prefix}/recipes/change-proposals`;

// Mirrors the backend ChangeProposalStatus enum. The generated API types are produced
// by `mise run dev:generate` and not checked in by hand, so the proposal-specific shapes
// live here until that generation runs in a frontend-enabled environment.
export type ChangeProposalStatus = "pending" | "accepted" | "rejected" | "withdrawn" | "stale";

export interface ChangeProposalUser {
  id: string;
  username?: string | null;
  fullName?: string | null;
}

export interface RecipeChangeProposalCreate {
  recipeId: string;
  proposedRecipe: RecipeDraft;
  note?: string | null;
}

export interface RecipeChangeProposalOut {
  id: string;
  recipeId: string;
  recipeVersion: number;
  proposedRecipe: Record<string, unknown>;
  status: ChangeProposalStatus;
  note?: string | null;
  reviewNote?: string | null;
  userId: string;
  user: ChangeProposalUser;
  reviewedById?: string | null;
  reviewedBy?: ChangeProposalUser | null;
  reviewedAt?: string | null;
  createdAt: string;
  updatedAt?: string | null;
}

export interface RecipeChangeFieldDiff {
  field: string;
  current: unknown;
  proposed: unknown;
}

export interface RecipeChangeProposalDiff {
  proposal: RecipeChangeProposalOut;
  currentRecipe: RecipeOut;
  diffs: RecipeChangeFieldDiff[];
  isStale: boolean;
}

export interface RecipeChangeProposalReview {
  note?: string | null;
}

export class RecipeChangeProposalsApi extends BaseAPI {
  baseRoute = baseRoute;

  constructor(requests: ApiRequestInstance) {
    super(requests);
  }

  async createOne(data: RecipeChangeProposalCreate) {
    return await this.requests.post<RecipeChangeProposalOut>(this.baseRoute, data);
  }

  async getAll(params?: { recipeId?: string; status?: ChangeProposalStatus }) {
    const url = params
      ? route(this.baseRoute, {
          recipe_id: params.recipeId,
          status: params.status,
        })
      : this.baseRoute;
    return await this.requests.get<RecipeChangeProposalOut[]>(url);
  }

  async getOne(id: string) {
    return await this.requests.get<RecipeChangeProposalOut>(`${this.baseRoute}/${id}`);
  }

  async getDiff(id: string) {
    return await this.requests.get<RecipeChangeProposalDiff>(`${this.baseRoute}/${id}/diff`);
  }

  async accept(id: string, review: RecipeChangeProposalReview = {}) {
    return await this.requests.post<RecipeOut>(`${this.baseRoute}/${id}/accept`, review);
  }

  async reject(id: string, review: RecipeChangeProposalReview = {}) {
    return await this.requests.post<RecipeChangeProposalOut>(`${this.baseRoute}/${id}/reject`, review);
  }

  async withdraw(id: string) {
    return await this.requests.post<RecipeChangeProposalOut>(`${this.baseRoute}/${id}/withdraw`, {});
  }
}
