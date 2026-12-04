import {

  createContext,

  useCallback,

  useContext,

  useEffect,

  useMemo,

  useRef,

  useState,

} from "react";



import { useAuth } from "./AuthContext";

import { apiClient, isMockMode } from "../api/apiClient";



import {

  analyzeThemes,

  sentimentCounts,

} from "../utils/themeAnalyzer";



import {

  computeRice,

  priorityFromScore,

} from "../utils/riceScore";





const AppDataContext = createContext(null);





// ---------------------------------------------------------

// INITIAL STATES

// ---------------------------------------------------------



const initialAppState = {

  loading: true,

  error: null,

  data: null,

};



const initialAnalysisState = {

  loading: true,

  running: false,

  error: null,

  latest: null,

  runs: [],



  // Uploaded dataset state.

  datasets: [],

  datasetsLoading: false,

  datasetsError: null,

};





// ---------------------------------------------------------

// NORMALIZE DATASET RESPONSE

// ---------------------------------------------------------



const normalizeDatasets = (responseData) => {
  const items = Array.isArray(responseData)
    ? responseData
    : Array.isArray(responseData?.items)
      ? responseData.items
      : Array.isArray(responseData?.datasets)
        ? responseData.datasets
        : [];

  return items
    .map((item) => {
      const importId = item.import_id ?? item.importId ?? null;
      const datasetName = item.dataset_name ?? item.datasetName ?? null;
      const datasetType = item.dataset_type ||
        (importId ? "import" : datasetName ? "legacy" : null);

      return {
        ...item,
        dataset_type: datasetType,
        import_id: importId,
        dataset_name: datasetName,
        fileName: item.fileName || item.file_name || item.filename ||
          item.name || datasetName || "Uploaded dataset",
        recordCount: Number(
          item.recordCount ?? item.record_count ?? item.count ?? 0
        ),
        importedAt: item.importedAt || item.imported_at ||
          item.createdAt || null,
      };
    })
    .filter((item) => {
      if (item.dataset_type === "import") {
        return typeof item.import_id === "string" && item.import_id.trim();
      }
      if (item.dataset_type === "legacy") {
        return typeof item.dataset_name === "string" && item.dataset_name.trim();
      }
      return false;
    });
};


// ---------------------------------------------------------
// NORMALIZE SAVED ANALYSIS RECORDS
// ---------------------------------------------------------

const normalizeAnalysisRecord = (record) => {
  if (!record || typeof record !== "object") return null;

  // APIs may return the analysis directly or wrap it in data/result.
  const candidates = [record, record.data, record.result, record.analysis_result, record.complete_analysis];
  const selected = candidates.find((candidate) =>
    candidate && typeof candidate === "object" &&
    (candidate.executive_summary || candidate.prioritization || candidate.roadmap || candidate.results)
  ) || record;

  return {
    ...record,
    ...selected,
    results: selected.results || record.results || selected.analysis?.results || {},
    executive_summary: selected.executive_summary || record.executive_summary || selected.analysis?.executive_summary || {},
    prioritization: selected.prioritization || record.prioritization || selected.analysis?.prioritization || null,
    roadmap: selected.roadmap || record.roadmap || selected.analysis?.roadmap || null,
    pipeline_type: selected.pipeline_type || record.pipeline_type || (selected.executive_summary || selected.roadmap || selected.prioritization ? "complete_product_analysis" : record.pipeline_type),
  };
};

// APPLICATION DATA PROVIDER

// ---------------------------------------------------------



export function AppDataProvider({ children }) {



  const {

    user,

    isLoading: authLoading,

  } = useAuth();



  const [state, setState] = useState(initialAppState);



  const [analysis, setAnalysis] = useState(

    initialAnalysisState

  );





  
  // Keep the active workspace without changing refreshAnalysis identity.
  const activeWorkspaceIdRef = useRef(null);
  activeWorkspaceIdRef.current = state.data?.activeWorkspaceId || null;

// -------------------------------------------------------

  // LOAD EXISTING APPLICATION DATA

  // -------------------------------------------------------



  const refresh = useCallback(async () => {



    try {



      const response = await apiClient.loadState();



      if (response.success) {



        setState({

          loading: false,

          error: null,

          data: response.data,

        });



      } else {



        setState({

          loading: false,

          error: response.message || "Could not load application data.",

          data: null,

        });



      }



      return response;



    } catch (error) {



      const message =

        error.message || "Could not load application data.";



      setState({

        loading: false,

        error: message,

        data: null,

      });



      return {

        success: false,

        message,

      };

    }



  }, []);





  // -------------------------------------------------------

  // LOAD UPLOADED DATASETS

  // -------------------------------------------------------



  const refreshDatasets = useCallback(async () => {



    if (!user) {

      return {

        success: false,

        message: "User is not authenticated.",

      };

    }



    if (

      typeof apiClient.feedback?.getDatasets !== "function"

    ) {



      const message = isMockMode

        ? "Uploaded dataset selection requires real API mode."

        : "Dataset retrieval is unavailable.";



      setAnalysis((previous) => ({

        ...previous,

        datasetsLoading: false,

        datasetsError: message,

        datasets: [],

      }));



      return {

        success: false,

        message,

      };

    }



    setAnalysis((previous) => ({

      ...previous,

      datasetsLoading: true,

      datasetsError: null,

    }));



    try {



      const workspaceId = activeWorkspaceIdRef.current;

      const response =

        await apiClient.feedback.getDatasets(workspaceId || null);



      if (!response.success) {



        setAnalysis((previous) => ({

          ...previous,

          datasetsLoading: false,

          datasetsError:

            response.message || "Could not load uploaded datasets.",

        }));



        return response;

      }



      const datasets = normalizeDatasets(

        response.data

      );



      setAnalysis((previous) => ({

        ...previous,

        datasetsLoading: false,

        datasetsError: null,

        datasets,

      }));



      return {

        success: true,

        data: datasets,

      };



    } catch (error) {



      const message =

        error.message || "Could not load uploaded datasets.";



      setAnalysis((previous) => ({

        ...previous,

        datasetsLoading: false,

        datasetsError: message,

      }));



      return {

        success: false,

        message,

      };

    }



  }, [user, state.data?.activeWorkspaceId]);





  // -------------------------------------------------------

  // LOAD SAVED AI ANALYSIS

  // -------------------------------------------------------



  const refreshAnalysis = useCallback(async (workspaceIdOverride) => {



    if (!user) {

      return {

        success: false,

        message: "User is not authenticated.",

      };

    }



    if (

      typeof apiClient.analysis?.getLatest !== "function" ||

      typeof apiClient.analysis?.getRuns !== "function"

    ) {



      const message = isMockMode

        ? "AI analysis requires real API mode."

        : "Analysis API is unavailable.";



      setAnalysis((previous) => ({

        ...previous,

        loading: false,

        running: false,

        error: message,

        latest: null,

        runs: [],

      }));



      return {

        success: false,

        message,

      };

    }



    setAnalysis((previous) => ({

      ...previous,

      loading: true,

      error: null,

    }));



    try {
      const workspaceId = workspaceIdOverride !== undefined
        ? workspaceIdOverride
        : activeWorkspaceIdRef.current;

      const [
        latestResponse,
        historyResponse,
      ] = await Promise.all([
        apiClient.analysis.getLatest(workspaceId || null),
        apiClient.analysis.getRuns(workspaceId || null, 20),
      ]);

      // The latest endpoint may return 404 when no analysis

      // has been saved. An empty history is valid.

      const latest = latestResponse.success

        ? normalizeAnalysisRecord(latestResponse.data)

        : null;



      const runs = historyResponse.success

        ? historyResponse.data?.items || []

        : [];



      const error = historyResponse.success

        ? null

        : historyResponse.message;



      setAnalysis((previous) => ({

        ...previous,

        loading: false,

        error,

        latest,

        runs,

      }));



      return {

        success: historyResponse.success,

        latest,

        runs,

        message: error,

      };



    } catch (error) {



      const message =

        error.message || "Could not retrieve AI analysis.";



      setAnalysis((previous) => ({

        ...previous,

        loading: false,

        error: message,

      }));



      return {

        success: false,

        message,

      };

    }



  }, [user]);





  // -------------------------------------------------------

  // RUN ALL FOUR AI AGENTS

  // -------------------------------------------------------



  const runAnalysis = useCallback(
    async (workspaceId = null, datasetSelection = null) => {
      if (!user) {
        return { success: false, message: "Please log in before running AI analysis." };
      }

      if (typeof apiClient.analysis?.run !== "function") {
        return { success: false, message: "AI analysis is unavailable in the current API mode." };
      }

      if (typeof datasetSelection === "string" && !datasetSelection.trim()) {
        return { success: false, message: "Please select a valid uploaded dataset." };
      }

      if (datasetSelection && typeof datasetSelection === "object") {
        const validImport = datasetSelection.dataset_type === "import" &&
          typeof datasetSelection.import_id === "string" && datasetSelection.import_id.trim();
        const validLegacy = datasetSelection.dataset_type === "legacy" &&
          typeof datasetSelection.dataset_name === "string" && datasetSelection.dataset_name.trim();
        if (!validImport && !validLegacy) {
          return { success: false, message: "Please select a valid dataset." };
        }
      }

      setAnalysis((previous) => ({ ...previous, running: true, error: null }));

      try {
        const response = await apiClient.analysis.run(workspaceId, datasetSelection);
        if (!response.success) {
          setAnalysis((previous) => ({
            ...previous,
            running: false,
            error: response.message || "Analysis failed.",
          }));
          return response;
        }

        const historyResponse = await apiClient.analysis.getRuns(
          workspaceId || state.data?.activeWorkspaceId || null,
          20
        );
        setAnalysis((previous) => ({
          ...previous,
          running: false,
          loading: false,
          error: historyResponse.success
            ? null
            : "Analysis was saved, but history could not be refreshed.",
          latest: normalizeAnalysisRecord(response.data),
          runs: historyResponse.success
            ? historyResponse.data?.items || []
            : previous.runs,
        }));
        return response;
      } catch (error) {
        const message = error?.message || "AI analysis could not be completed.";
        setAnalysis((previous) => ({ ...previous, running: false, error: message }));
        return { success: false, message };
      }
    },
    [user, state.data?.activeWorkspaceId]
  );


    // ---------------------------------------------------------
  // RUN COMPLETE PRODUCT ANALYSIS
  // ---------------------------------------------------------

  const runCompleteAnalysis = useCallback(
    async (workspaceId = null, datasetSelection = null) => {
      if (!user) {
        return {
          success: false,
          message: "Please log in before running AI analysis.",
        };
      }

      if (typeof apiClient.analysis?.runComplete !== "function") {
        return {
          success: false,
          message: "Complete AI analysis is unavailable in the current API mode.",
        };
      }

      const workspaces = state.data?.workspaces || [];
      const activeWorkspaceId = state.data?.activeWorkspaceId || null;
      const selectedWorkspaceId = workspaceId || activeWorkspaceId;

      const activeWorkspace = workspaces.find(
        (workspace) => workspace.id === selectedWorkspaceId
      );

      if (!activeWorkspace?.name?.trim()) {
        return {
          success: false,
          message: "Please create or select a workspace before running complete analysis.",
        };
      }

      if (typeof datasetSelection === "string" && !datasetSelection.trim()) {
        return {
          success: false,
          message: "Please select a valid uploaded dataset.",
        };
      }

      let datasetPayload = {};

      if (typeof datasetSelection === "string") {
        datasetPayload.importId = datasetSelection.trim();
      } else if (datasetSelection && typeof datasetSelection === "object") {
        if (
          datasetSelection.dataset_type === "import" &&
          typeof datasetSelection.import_id === "string" &&
          datasetSelection.import_id.trim()
        ) {
          datasetPayload.importId = datasetSelection.import_id.trim();
        } else if (
          datasetSelection.dataset_type === "legacy" &&
          typeof datasetSelection.dataset_name === "string" &&
          datasetSelection.dataset_name.trim()
        ) {
          datasetPayload.datasetName = datasetSelection.dataset_name.trim();
        } else {
          return {
            success: false,
            message: "Please select a valid dataset.",
          };
        }
      }

      const runId = `complete-analysis-${globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(16).slice(2)}`}`;
      const payload = {
        runId,
        workspaceId: selectedWorkspaceId,
        productName: activeWorkspace.name.trim(),
        productContext: activeWorkspace.description || null,
        prioritizationStrategy: "balanced",
        batchSize: 500,
        ...datasetPayload,
      };

      setAnalysis((previous) => ({
        ...previous, running: true, error: null, modelEvents: [], activeModel: null,
      }));

      let closeModelStream = null;
      try {
        // Open the authenticated event stream before starting the long-running POST.
        closeModelStream = apiClient.analysis.subscribeModelActivity?.(runId, (event) => {
          setAnalysis((previous) => ({
            ...previous,
            modelEvents: [...(previous.modelEvents || []).slice(-99), event],
            activeModel: event.event === "model_attempt_started"
              ? { agent: event.agent, provider: event.provider, model: event.model }
              : event.event === "model_switched"
                ? { agent: event.agent, provider: event.to_provider, model: event.to_model }
                : previous.activeModel,
          }));
        }, () => {});
        const response = await apiClient.analysis.runComplete(payload);
        closeModelStream?.();

        if (!response.success) {
          setAnalysis((previous) => ({
            ...previous,
            running: false,
            error: response.message || "Complete analysis failed.",
          }));

          return response;
        }

        const historyResponse = await apiClient.analysis.getRuns(
          selectedWorkspaceId,
          20
        );

        setAnalysis((previous) => ({
          ...previous,
          running: false,
          loading: false,
          error: historyResponse.success
            ? null
            : "Analysis was saved, but history could not be refreshed.",
          latest: normalizeAnalysisRecord(response.data),
          runs: historyResponse.success
            ? historyResponse.data?.items || []
            : previous.runs,
        }));

        // Re-fetch canonical Mongo-backed application state so newly persisted
        // features, PRDs and roadmap records appear without a page reload.
        const stateRefresh = await refresh();
        if (!stateRefresh?.success) {
          console.warn("Analysis completed, but application data refresh failed:", stateRefresh?.message);
        }
        return response;
      } catch (error) {
        closeModelStream?.();
        const message =
          error?.message || "Complete AI analysis could not be completed.";

        setAnalysis((previous) => ({
          ...previous,
          running: false,
          error: message,
        }));

        return {
          success: false,
          message,
        };
      }
    },
    [user, state.data, refresh]
  );

  // -------------------------------------------------------
  // RETRIEVE A PARTICULAR ANALYSIS RUN

  // -------------------------------------------------------



  const getAnalysisRun = useCallback(async (runId) => {



    if (typeof apiClient.analysis?.getById !== "function") {

      return {

        success: false,

        message: "Analysis retrieval is unavailable.",

      };

    }



    return apiClient.analysis.getById(runId);



  }, []);





  // -------------------------------------------------------

  // LOAD DATA AFTER AUTHENTICATION RESTORATION

  // -------------------------------------------------------



  useEffect(() => {
    if (authLoading) return;

    if (!user) {
      setState({
        ...initialAppState,
        loading: false,
      });

      setAnalysis({
        ...initialAnalysisState,
        loading: false,
      });

      return;
    }

    let cancelled = false;

    const loadInitialData = async () => {
      const stateResponse = await refresh();

      if (cancelled || !stateResponse?.success) return;

      const workspaceId = stateResponse.data?.activeWorkspaceId || null;
      await Promise.all([refreshAnalysis(workspaceId), refreshDatasets()]);
    };

    loadInitialData();

    return () => {
      cancelled = true;
    };
  }, [user, authLoading, refresh, refreshAnalysis, refreshDatasets]);





  // -------------------------------------------------------

  // DERIVED APPLICATION DATA

  // -------------------------------------------------------



  const derived = useMemo(() => {



    const d = state.data;



    if (!d) {

      return null;

    }



    const feedback = d.feedback || [];

    const themes = d.themes || [];

    const features = d.features || [];

    const prds = d.prds || [];



    const themeStats = analyzeThemes(

      feedback,

      themes

    );



    const scored = features.map((feature) => {



      const {

        score,

        error,

      } = computeRice(feature);



      return {

        ...feature,

        rice: score,

        riceError: error,

      };

    });



    const allScores = scored.map(

      (feature) => feature.rice

    );



    const prioritized = scored

      .map((feature) => ({

        ...feature,

        priority: priorityFromScore(

          feature.rice,

          allScores

        ),

      }))

      .sort(

        (a, b) => b.rice - a.rice

      );



    return {

      feedbackCount: feedback.length,



      activeThemes: themeStats.filter(

        (theme) => theme.count > 0

      ).length,



      prioritizedCount: prioritized.length,



      prdCount: prds.length,



      themeStats,



      prioritized,



      sentiment: sentimentCounts(feedback),

    };



  }, [state.data]);





  // -------------------------------------------------------

  // CONTEXT VALUE

  // -------------------------------------------------------



  const value = useMemo(() => ({



    // Existing application state.

    loading: state.loading,

    error: state.error,

    raw: state.data,

    derived,

    refresh,



    // AI analysis state.

    analysis,



    // AI analysis actions.

    runAnalysis,
    runCompleteAnalysis,
    refreshAnalysis,
    getAnalysisRun,


    // Dataset actions.

    refreshDatasets,



  }), [

    state,

    derived,

    refresh,

    analysis,

    runAnalysis,

    refreshAnalysis,

    getAnalysisRun,

    refreshDatasets,

  ]);





  return (

    <AppDataContext.Provider value={value}>

      {children}

    </AppDataContext.Provider>

  );

}





// ---------------------------------------------------------

// CUSTOM HOOK

// ---------------------------------------------------------



export const useAppData = () => {



  const ctx = useContext(AppDataContext);



  if (!ctx) {

    throw new Error(

      "useAppData must be used inside AppDataProvider"

    );

  }



  return ctx;

};
