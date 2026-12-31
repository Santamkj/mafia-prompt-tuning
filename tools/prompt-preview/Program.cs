using System.Net;
using System.Net.Http.Headers;
using System.Text.Json;
using MafiaSimulation.AgentFrameworkService;
using Microsoft.Extensions.Logging.Abstractions;

if (args.Length != 2)
{
    Console.Error.WriteLine("Usage: PromptPreview BASE_CATALOG RELEASE_MANIFEST");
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

internal sealed class LocalManifest(string path) : HttpMessageHandler
{
    protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
    {
        var content = new StreamContent(File.OpenRead(path));
        content.Headers.ContentType = new MediaTypeHeaderValue("application/json");
        return Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK) { Content = content });
    }
}
