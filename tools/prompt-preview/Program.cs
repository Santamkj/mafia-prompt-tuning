using System.Net;
using System.Net.Http.Headers;
using System.Text.Json;
using MafiaSimulation.AgentFrameworkService;
using Microsoft.Extensions.Logging.Abstractions;

if (args.Length is < 2 or > 3 || args.Length == 3 && args[2] != "--replay-action")
{
    Console.Error.WriteLine("Usage: PromptPreview BASE_CATALOG RELEASE_MANIFEST [--replay-action]");
    return 2;
}

Environment.SetEnvironmentVariable(PromptDefaultCatalog.EnvironmentKey, args[0]);
using var source = new LocalManifest(args[1]);
using var catalog = new PublishedPromptCatalog(new HttpClient(source, disposeHandler: false),
    NullLogger<PublishedPromptCatalog>.Instance, enabled: true);
await catalog.RefreshAsync();
PublishedPromptRelease? release = catalog.Current;
if (release == null)
{
    Console.Error.WriteLine("The server rejected this prompt selection.");
    return 1;
}

if (args.Length == 3)
{
    var input = await JsonSerializer.DeserializeAsync<ActionReplayInput>(Console.OpenStandardInput(), JsonDefaults.Options);
    if (input == null || input.Language is not ("ko" or "en") || input.Scenes is not { Count: >= 1 and <= 16 })
        throw new InvalidOperationException("Expected a language and up to sixteen synthetic action scenes.");

    bool english = input.Language == "en";
    var request = new CreateSessionRequest("", input.Language, "", null!, [], PromptMode: "default");
    (PromptSet prompts, SessionPromptVersion version) = PromptDefaultCatalog.Resolve(request, release);
    if (version.EffectiveVersion != release.Defaults[input.Language].Version || version.Source != "default")
        throw new InvalidOperationException("Could not resolve the requested action replay pack.");

    string listener = english ? "Jeongmin" : "정민";
    var speaker = new AgentSpec("npc-a", english ? "Seoyun" : "서윤", false,
        english ? "A citizen who checks facts before responding." : "사실을 확인한 뒤에 답하는 시민", "", "");
    string system = PromptFactory.BuildAgentInstructions(speaker, prompts, input.Language);
    var scenes = new Dictionary<string, string>(StringComparer.Ordinal);
    foreach (ActionReplayScene scene in input.Scenes)
    {
        if (string.IsNullOrWhiteSpace(scene.Id) || scene.Id.Length > 48 || scene.Day is < 2 or > 100 ||
            string.IsNullOrWhiteSpace(scene.Question) || scene.Question.Length > 2_000 ||
            string.IsNullOrWhiteSpace(scene.Record) || scene.Record.Length > 2_000)
            throw new InvalidOperationException("Invalid synthetic action scene.");

        var action = new AgentActionRequest("fixture-replay", speaker.AgentId, "dialogue", "npc-b", listener,
            false, scene.Question, 2, scene.Day, "Day", 0, 0, 0, 0);
        var memory = new GameEventRequest("System", "", scene.Record, "public", scene.Day - 1, "Voting", "Vote");
        scenes.Add(scene.Id, PromptFactory.BuildActionTask(action, prompts, [memory]));
    }
    Console.WriteLine(JsonSerializer.Serialize(new { version, system, scenes }, JsonDefaults.Options));
    return 0;
}

var versions = new Dictionary<string, SessionPromptVersion>(StringComparer.Ordinal);
foreach (string language in new[] { "ko", "en" })
{
    SessionPromptVersion? version = PromptDefaultCatalog.Current(language, release);
    if (version == null || version.EffectiveVersion != release.Defaults[language].Version)
    {
        Console.Error.WriteLine("The expected prompt version could not be resolved.");
        return 1;
    }
    versions.Add(language, version);
}

Console.WriteLine(JsonSerializer.Serialize(versions, JsonDefaults.Options));
return 0;

internal sealed record ActionReplayInput(string Language, List<ActionReplayScene> Scenes);
internal sealed record ActionReplayScene(string Id, int Day, string Record, string Question);

internal sealed class LocalManifest(string path) : HttpMessageHandler
{
    protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
    {
        var content = new StreamContent(File.OpenRead(path));
        content.Headers.ContentType = new MediaTypeHeaderValue("application/json");
        return Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK) { Content = content });
    }
}
