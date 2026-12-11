package extproc

import (
	"context"
	"fmt"
	"testing"

	core "github.com/envoyproxy/go-control-plane/envoy/config/core/v3"
	ext_proc "github.com/envoyproxy/go-control-plane/envoy/service/ext_proc/v3"
	"github.com/stretchr/testify/require"

	"github.com/vllm-project/semantic-router/src/semantic-router/pkg/config"
	"github.com/vllm-project/semantic-router/src/semantic-router/pkg/routerreplay/store"
	"github.com/vllm-project/semantic-router/src/semantic-router/pkg/selection"
	"github.com/vllm-project/semantic-router/src/semantic-router/pkg/sessiontelemetry"
)

type threadObservationSelector struct {
	selectionResultSelector
	observed *selection.SelectionContext
}

func (s *threadObservationSelector) Select(ctx context.Context, selCtx *selection.SelectionContext) (*selection.SelectionResult, error) {
	s.observed = selCtx
	return s.selectionResultSelector.Select(ctx, selCtx)
}

func TestStatelessResponsesKeepThreadRoutingObservations(t *testing.T) {
	t.Run("protection disabled", func(t *testing.T) {
		testStatelessResponsesKeepThreadRoutingObservations(t, false)
	})
	t.Run("protection enabled", func(t *testing.T) {
		testStatelessResponsesKeepThreadRoutingObservations(t, true)
	})
}

func testStatelessResponsesKeepThreadRoutingObservations(t *testing.T, protectionEnabled bool) {
	t.Helper()
	sessiontelemetry.ResetLastModelForTesting()
	sessiontelemetry.ResetRouterSessionMemoryForTesting()
	t.Cleanup(sessiontelemetry.ResetLastModelForTesting)
	t.Cleanup(sessiontelemetry.ResetRouterSessionMemoryForTesting)
	cfg, err := config.ParseYAMLBytes([]byte(fmt.Sprintf(`
version: v0.5
providers:
  models:
    - name: model-a
      api_format: openai
      backend_refs: [{name: a, provider: openai, endpoint: "https://api.example.com/v1"}]
    - name: model-b
      api_format: openai
      backend_refs: [{name: b, provider: openai, endpoint: "https://api.example.com/v1"}]
entrypoints:
  - model_names: [vllm-sr/auto]
    recipe: codex
    default: true
  - model_names: [vllm-sr/alternate]
    recipe: alternate
recipes:
  - name: codex
    decisions:
      - name: route
        rules: {operator: AND, conditions: []}
        modelRefs: [{model: model-a}, {model: model-b}]
  - name: alternate
    decisions:
      - name: route
        rules: {operator: AND, conditions: []}
        modelRefs: [{model: model-a}, {model: model-b}]
global:
  router:
    headers:
      session_id_headers: [session-id]
    learning:
      enabled: %t
      adaptation: {enabled: false}
      protection:
        enabled: %t
        identity:
          headers: {session: session-id, agent: thread-id}
  services:
    response_api: {enabled: true, store_backend: memory}
    router_replay: {store_backend: memory}
  plugins:
    - type: router_replay
      configuration: {enabled: true}
`, protectionEnabled, protectionEnabled)))
	require.NoError(t, err)
	router := newParityRouter(t, cfg)
	router.CredentialResolver = newTestCredentialResolver(cfg)
	selector := &threadObservationSelector{}
	for _, recipe := range []config.RecipeName{"codex", "alternate"} {
		registry := router.RecipeModelSelectors[recipe]
		require.NotNil(t, registry)
		registry.Register(selection.MethodStatic, selector)
	}

	const run = "codex-thread-observation-run"
	const child = "codex-thread-observation-child"
	const weatherTools = `,"tools":[{"type":"function","name":"get_weather","parameters":{"type":"object"}}]`
	const weatherPrompt = `"input":"What is the weather in Paris?"`
	const weatherContinuation = `"input":[{"role":"user","content":"What is the weather in Paris?"},
		{"type":"function_call","name":"get_weather","arguments":"{}","call_id":"call_weather"},
		{"type":"function_call_output","call_id":"call_weather","output":"sunny"}]`
	const weatherToolCall = `"message":{"role":"assistant","content":null,"tool_calls":[{
		"id":"call_weather","type":"function","function":{"name":"get_weather","arguments":"{}"}}]},"finish_reason":"tool_calls"`
	for _, turn := range []struct {
		name, thread, parent, model, previousModel string
		requestFields, toolCall                    string
		idleKnown                                  bool
		omitThreadHeader                           bool
		alternateRecipe                            bool
	}{
		{name: "root starts", thread: run, model: "model-a", requestFields: weatherPrompt + weatherTools, toolCall: weatherToolCall},
		{
			name: "root continues after a tool call", thread: run, model: "model-a", requestFields: weatherContinuation + weatherTools,
			previousModel: "model-a", idleKnown: true,
		},
		{
			name: "root resumes with rewritten history", thread: run, model: "model-a", requestFields: `"input":"Resume from the summary"`,
			previousModel: "model-a", idleKnown: true,
		},
		{name: "child starts cold", thread: child, parent: run, model: "model-b"},
		{name: "child resumes", thread: child, parent: run, model: "model-b", previousModel: "model-b", idleKnown: true},
		{name: "root resumes", thread: run, model: "model-a", previousModel: "model-a", idleKnown: true},
		{
			name: "shared session without the configured thread header", thread: child, parent: run, model: "model-b",
			previousModel: "model-a", idleKnown: true, omitThreadHeader: true,
		},
		{name: "root starts cold in another recipe", thread: run, model: "model-b", alternateRecipe: true},
	} {
		t.Run(turn.name, func(t *testing.T) {
			selector.result = &selection.SelectionResult{SelectedModel: turn.model, Method: selection.MethodStatic}
			selector.observed = nil
			ctx := &RequestContext{Headers: map[string]string{}, TraceContext: t.Context()}
			headers := newRequestHeaders("POST", "/v1/responses")
			identity := codexRunHeaders(run, turn.thread, turn.parent)
			if turn.omitThreadHeader {
				delete(identity, "thread-id")
			}
			for key, value := range identity {
				headers.RequestHeaders.Headers.Headers = append(headers.RequestHeaders.Headers.Headers, &core.HeaderValue{Key: key, Value: value})
			}
			stream := NewMockStream(nil)
			require.NoError(t, router.processRequestHeaders(stream, headers, ctx))
			fields := turn.requestFields
			if fields == "" {
				fields = `"input":"continue the task"`
			}
			recipe, entrypoint := config.RecipeName("codex"), "vllm-sr/auto"
			if turn.alternateRecipe {
				recipe, entrypoint = "alternate", "vllm-sr/alternate"
			}
			request := fmt.Sprintf(`{"model":%q,"store":false,%s}`, entrypoint, fields)
			require.NoError(t, router.processRequestBody(stream, &ext_proc.ProcessingRequest_RequestBody{
				RequestBody: &ext_proc.HttpBody{Body: []byte(request), EndOfStream: true},
			}, ctx))
			require.NotEmpty(t, stream.Responses)
			reply := stream.Responses[len(stream.Responses)-1]
			require.Nil(t, reply.GetImmediateResponse(), "%s", reply.GetImmediateResponse().GetBody())
			require.Equal(t, recipe, ctx.Routing.RecipeName())
			require.Equal(t, turn.model, ctx.VSRSelectedModel)
			require.NotNil(t, selector.observed, "request must reach the selector")
			session := selector.observed.AgenticSession
			require.NotNil(t, session, "the selector must receive routing observations")
			if turn.name == "child starts cold" {
				require.Equal(t, "model-a", ctx.PreviousModel, "the shared run already has a previous model")
				if protectionEnabled {
					require.NotEmpty(t, ctx.VSRLearningSessionID, "Protection must recognize the child")
					require.True(t, ctx.protectionKeyApart, "Protection must keep the child apart from the shared run")
				}
			}
			require.Equal(t, turn.previousModel, session.PreviousModel, "previous model visible to the selector")
			require.Equal(t, turn.idleKnown, session.IdleKnown, "idle history visible to the selector")
			require.NotNil(t, selector.observed.CacheAffinityCtx)
			require.Equal(t, turn.previousModel, selector.observed.CacheAffinityCtx.PreviousModel, "previous model used for cache affinity")

			choice := turn.toolCall
			if choice == "" {
				choice = `"message":{"role":"assistant","content":"ok"},"finish_reason":"stop"`
			}
			body := answerMessagesTurn(t, router, ctx, "application/json", fmt.Sprintf(`{
				"id":"chatcmpl-observation", "object":"chat.completion", "created":1700000000,
				"model":%q, "choices":[{"index":0,%s}],
				"usage":{"prompt_tokens":5,"completion_tokens":1,"total_tokens":6}
			}`, turn.model, choice))
			if turn.toolCall != "" {
				require.Contains(t, body, `"type":"function_call"`)
			}
			require.NotEmpty(t, ctx.RouterReplayID, "dispatch must start Replay")
			recorder := router.resolveReplayRecorder(ctx, ctx.VSRSelectedDecisionName)
			require.NotNil(t, recorder)
			record, ok := recorder.GetRecord(ctx.RouterReplayID)
			require.True(t, ok, "Replay must record each request")
			require.Equal(t, run, record.SessionID)
			require.Equal(t, string(recipe), record.Recipe)
			wantAgent := store.AgentIdentity{Harness: store.HarnessCodex, RequestClass: config.AgentRequestClassMain}
			if turn.parent != "" {
				wantAgent.ID, wantAgent.Kind = shortLearningIdentityHash(turn.thread), "collab_spawn"
				wantAgent.RequestClass = config.AgentRequestClassSubagent
			}
			require.Equal(t, &wantAgent, record.Agent)
		})
	}
}
