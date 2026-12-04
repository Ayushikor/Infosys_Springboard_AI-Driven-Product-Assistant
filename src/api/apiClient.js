
import axios from "axios";

import { apiConfig } from "./apiConfig";
import { mockApi } from "./mockApi";

// =========================================================
// AXIOS CLIENT
// =========================================================

const http = axios.create({
  baseURL: apiConfig.baseUrl,
  timeout: 10000,
  withCredentials: true,
});

// =========================================================
// REQUEST HANDLER
// =========================================================

const realRequest = async (
  method,
  url,
  body,
  requestConfig = {}
) => {
  try {
    const response = await http.request({
      method,
      url,
      ...(body !== undefined ? { data: body } : {}),
      ...requestConfig,
    });

    return response.data;
  } catch (err) {
    const message = err.response
      ? err.response.data?.message ||
        err.response.data?.detail ||
        `Server responded with ${err.response.status}`
      : `Cannot reach backend at ${apiConfig.baseUrl}. Is the server running?`;

    return {
      success: false,
      data: null,
      message,
      error: err.response?.data || err.message,
      status: err.response?.status || null,
    };
  }
};

// =========================================================
// REAL API
// =========================================================

const realApi = {
  // =======================================================
  // AUTHENTICATION
  // =======================================================

  auth: {
    login: (email, password) =>
      realRequest("post", "/auth/login", {
        email,
        password,
      }),

    register: (payload) =>
      realRequest("post", "/auth/register", payload),

    logout: () =>
      realRequest("post", "/auth/logout"),

    currentUser: () =>
      realRequest("get", "/auth/me"),
  },

  // =======================================================
  // ADMIN
  // =======================================================

  admin: {
    getUsers: () =>
      realRequest("get", "/admin/users"),

    updateRole: (userId, role) =>
      realRequest(
        "patch",
        `/admin/users/${encodeURIComponent(userId)}/role`,
        { role }
      ),

    updateStatus: (userId, isActive) =>
      realRequest(
        "patch",
        `/admin/users/${encodeURIComponent(userId)}/status`,
        { isActive }
      ),

    getAuditLogs: () =>
      realRequest("get", "/admin/audit-logs"),
  },

  // =======================================================
  // APPLICATION STATE
  // =======================================================

  loadState: () =>
    realRequest("get", "/state", undefined, {
      timeout: 30000,
    }),

    // =======================================================
// REFRESH ALL PRODUCT DATA
// =======================================================

refreshProductData: async (workspaceId = null) => {
  const [
    state,
    features,
    prds,
    roadmap,
    latestAnalysis,
  ] = await Promise.all([
    realRequest("get", "/state", undefined, {
      timeout: 30000,
    }),

    realRequest("get", "/features"),

    realRequest("get", "/prds"),

    realRequest("get", "/roadmap"),

    realRequest(
      "get",
      "/analysis/runs/latest",
      undefined,
      {
        params: workspaceId
          ? { workspaceId }
          : {},
      }
    ),
  ]);

  const results = {
    state,
    features,
    prds,
    roadmap,
    latestAnalysis,
  };

  const failed = Object.entries(results)
    .filter(([, response]) => !response?.success)
    .map(([key, response]) => ({
      resource: key,
      message: response?.message || "Request failed",
      status: response?.status || null,
    }));

  return {
    success: failed.length === 0,
    data: {
      state: state?.data ?? null,
      features: features?.data ?? [],
      prds: prds?.data ?? [],
      roadmap: roadmap?.data ?? [],
      latestAnalysis: latestAnalysis?.data ?? null,
    },
    errors: failed,
  };
},

  // =======================================================
  // FEEDBACK
  // =======================================================

  feedback: {
    getAll: () =>
      realRequest("get", "/feedback"),

    create: (data) =>
      realRequest("post", "/feedback", data),

    update: (id, data) =>
      realRequest(
        "put",
        `/feedback/${encodeURIComponent(id)}`,
        data
      ),

    remove: (id) =>
      realRequest(
        "delete",
        `/feedback/${encodeURIComponent(id)}`
      ),

    getDatasets: (workspaceId = null) =>
      realRequest("get", "/feedback/datasets", undefined, {
        params: workspaceId ? { workspaceId } : {},
      }),

    deleteDataset: (importId) =>
      realRequest(
        "delete",
        `/feedback/datasets/${encodeURIComponent(importId)}`
      ),

    clearDatasets: () =>
      realRequest("delete", "/feedback/datasets"),

    importMany: (
      rows,
      fileName = "Uploaded dataset"
    ) =>
      realRequest("post", "/feedback/import", {
        records: rows,
        fileName,
      }),
  },

  // =======================================================
  // WORKSPACES
  // =======================================================

  workspaces: {
    getAll: () =>
      realRequest("get", "/workspaces"),

    create: (data) =>
      realRequest("post", "/workspaces", data),

    update: (id, data) =>
      realRequest(
        "put",
        `/workspaces/${encodeURIComponent(id)}`,
        data
      ),

    switchTo: (id) =>
      realRequest(
        "post",
        `/workspaces/${encodeURIComponent(id)}/switch`
      ),

    reset: (id, confirmation = "RESET") =>
      realRequest(
        "post",
        `/workspaces/${encodeURIComponent(id)}/reset`,
        { confirmation }
      ),
  },

  // =======================================================
  // THEMES
  // =======================================================

  themes: {
    getAll: () =>
      realRequest("get", "/themes"),

    saveKeywords: (id, keywords) =>
      realRequest(
        "put",
        `/themes/${encodeURIComponent(id)}/keywords`,
        { keywords }
      ),
  },

  // =======================================================
  // FEATURE PRIORITIZATION
  // =======================================================

  prioritization: {
    getAll: () =>
      realRequest("get", "/features"),

    create: (data) =>
      realRequest("post", "/features", data),

    update: (id, data) =>
      realRequest(
        "put",
        `/features/${encodeURIComponent(id)}`,
        data
      ),

    remove: (id) =>
      realRequest(
        "delete",
        `/features/${encodeURIComponent(id)}`
      ),
  },

  // =======================================================
  // PRDs
  // =======================================================

  prds: {
    getAll: () =>
      realRequest("get", "/prds"),

    create: (data) =>
      realRequest("post", "/prds", data),

    update: (id, data) =>
      realRequest(
        "put",
        `/prds/${encodeURIComponent(id)}`,
        data
      ),

    /**
     * Generate a roadmap from an approved PRD.
     *
     * Backend endpoint:
     * POST /prds/{prd_id}/generate-roadmap
     *
     * This endpoint should:
     * 1. Validate that the PRD exists.
     * 2. Validate that the PRD is approved.
     * 3. Invoke the AI roadmap generation service.
     * 4. Persist generated milestones.
     * 5. Link milestones to the PRD.
     * 6. Prevent duplicate generation.
     */
    generateRoadmap: (id) =>
      realRequest(
        "post",
        `/prds/${encodeURIComponent(id)}/generate-roadmap`,
        {},
        {
          timeout: 180000,
        }
      ),

    remove: (id) =>
      realRequest(
        "delete",
        `/prds/${encodeURIComponent(id)}`
      ),
  },

  // =======================================================
  // ROADMAP
  // =======================================================

  roadmap: {
    getAll: () =>
      realRequest("get", "/roadmap"),

    create: (data) =>
      realRequest("post", "/roadmap", data),

    update: (id, data) =>
      realRequest(
        "put",
        `/roadmap/${encodeURIComponent(id)}`,
        data
      ),

    remove: (id) =>
      realRequest(
        "delete",
        `/roadmap/${encodeURIComponent(id)}`
      ),

    /**
     * Request AI roadmap recommendations.
     *
     * Existing AI recommendation endpoint:
     * POST /roadmap/recommendations
     */
    getRecommendations: (payload = {}) =>
      realRequest(
        "post",
        "/roadmap/recommendations",
        payload,
        {
          timeout: 180000,
        }
      ),
  },

  // =======================================================
  // DASHBOARD
  // =======================================================

  dashboard: {
    getActivity: () =>
      realRequest("get", "/activity"),
  },

  // =======================================================
  // NOTIFICATIONS
  // =======================================================

  notifications: {
    getAll: (limit = 50) =>
      realRequest(
        "get",
        "/notifications",
        undefined,
        {
          params: { limit },
        }
      ),

    getUnreadCount: () =>
      realRequest("get", "/notifications/unread-count"),

    markAsRead: (notificationId) =>
      realRequest(
        "patch",
        `/notifications/${encodeURIComponent(
          notificationId
        )}/read`
      ),

    markAllAsRead: () =>
      realRequest(
        "patch",
        "/notifications/read-all"
      ),

    remove: (notificationId) =>
      realRequest(
        "delete",
        `/notifications/${encodeURIComponent(
          notificationId
        )}`
      ),

    clearAll: () =>
      realRequest("delete", "/notifications"),

    createTest: () =>
      realRequest(
        "post",
        "/notifications/test"
      ),
  },

  // =======================================================
  // AI ANALYSIS
  // =======================================================

  analysis: {
    run: (
      workspaceId = null,
      datasetSelection = null
    ) => {
      const payload = {
        ...(workspaceId !== null &&
        workspaceId !== undefined
          ? { workspaceId }
          : {}),
      };

      // Backward compatibility with import ID strings.
      if (
        typeof datasetSelection === "string" &&
        datasetSelection.trim()
      ) {
        payload.importId =
          datasetSelection.trim();
      } else if (
        datasetSelection?.dataset_type === "legacy"
      ) {
        payload.datasetName =
          datasetSelection.dataset_name;
      } else if (
        datasetSelection?.dataset_type === "import" &&
        datasetSelection.import_id
      ) {
        payload.importId =
          datasetSelection.import_id;
      }

      return realRequest(
        "post",
        "/analysis/run",
        payload,
        {
          timeout: 330000,
        }
      );
    },

    runComplete: (payload) =>
      realRequest(
        "post",
        "/analysis/complete",
        payload,
        { timeout: 900000 }
      ),

    getRuns: (
      workspaceId = null,
      limit = 20
    ) =>
      realRequest(
        "get",
        "/analysis/runs",
        undefined,
        {
          params: {
            ...(workspaceId
              ? { workspaceId }
              : {}),
            limit,
          },
        }
      ),

    getLatest: (workspaceId = null) =>
      realRequest(
        "get",
        "/analysis/runs/latest",
        undefined,
        {
          params: workspaceId
            ? { workspaceId }
            : {},
        }
      ),

    getById: (runId) =>
      realRequest(
        "get",
        `/analysis/runs/${encodeURIComponent(runId)}`
      ),
  },

  // =======================================================
  // PREFERENCES
  // =======================================================

  preferences: {
    update: (data) =>
      realRequest(
        "put",
        "/preferences",
        data
      ),
  },

  // =======================================================
  // CHAT
  // =======================================================

  chat: {
    sendMessage: (payload) =>
      realRequest(
        "post",
        "/chat",
        payload,
        {
          timeout: 130000,
        }
      ),

    getConversations: () =>
      realRequest(
        "get",
        "/chat/conversations"
      ),

    getConversation: (conversationId) =>
      realRequest(
        "get",
        `/chat/conversations/${encodeURIComponent(
          conversationId
        )}`
      ),

    saveConversation: (
      conversationId,
      payload
    ) =>
      realRequest(
        "put",
        `/chat/conversations/${encodeURIComponent(
          conversationId
        )}`,
        payload,
        {
          timeout: 30000,
        }
      ),

    deleteConversation: (conversationId) =>
      realRequest(
        "delete",
        `/chat/conversations/${encodeURIComponent(
          conversationId
        )}`
      ),

    // Legacy endpoints retained for compatibility.
    getHistory: () =>
      realRequest("get", "/chat"),

    saveHistory: (messages) =>
      realRequest(
        "put",
        "/chat",
        { messages }
      ),

    // Deletes all chat history for this user.
    // New Chat must NOT call this.
    clear: () =>
      realRequest(
        "delete",
        "/chat"
      ),
  },
};

// =========================================================
// EXPORT
// =========================================================

export const apiClient = apiConfig.isMock
  ? mockApi
  : realApi;

export const isMockMode = apiConfig.isMock;
