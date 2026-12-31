using System.Text.Json;
using MafiaSimulation.AgentFrameworkService;

var jsonOptions = new JsonSerializerOptions(JsonSerializerDefaults.Web);
var input = JsonSerializer.Deserialize<ReplayInput>(await Console.In.ReadToEndAsync(), jsonOptions)
    ?? throw new InvalidOperationException("Replay input is required.");
string language = input.Language ?? "ko";
if (language is not ("ko" or "en"))
    throw new InvalidOperationException("Replay language must be Korean or English.");
bool english = language == "en";
var rendered = input.Scenes.Select(scene =>
{
    var speaker = new AgentSpec("npc-a", english ? "Seoyun" : "서윤", false,
        english ? "A citizen who checks the facts and responds briefly." : "사실을 확인한 뒤 짧게 답하는 시민", "", "");
    var listener = new AgentSpec("npc-b", english ? "Jeongmin" : "정민", false, "", "", "");
    AgentSpec[] participants = [listener, speaker];
    string task = PromptFactory.BuildDialogueTask(input.Prompts, participants, scene.Day, 2, 2, []);
    string baseline = PromptFactory.BuildAgentTurnTask(input.Prompts, task, speaker, scene.Memories, scene.History);
    var fact = PublicVoteGrounding.ResolveQuestion(scene.History.LastOrDefault(), scene.Day, speaker.AgentId,
        scene.Memories.Concat(scene.Ballots), target => scene.Names.GetValueOrDefault(target))
        ?? throw new InvalidOperationException("Expected a question about the speaker's previous vote.");
    var reply = new AgentAction();
    PublicVoteGrounding.ApplyReply(reply, fact, language);
    return new
    {
        scene.Id,
        System = PromptFactory.BuildAgentInstructions(speaker, input.Prompts, language),
        Baseline = baseline,
        Candidate = PublicVoteGrounding.Attach(baseline, fact, language, includeFollowUp: false),
        Contextual = PublicVoteGrounding.Attach(baseline, fact, language),
        Fact = fact,
        GuardedReply = reply.DialogueContent,
        ContextualReplies = PublicVoteGrounding.FollowUps(language).Keys.ToDictionary(id => id, id =>
        {
            var choice = new AgentAction { PublicVoteFollowUp = id };
            PublicVoteGrounding.ApplyReply(choice, fact, language);
            return choice.DialogueContent;
        }),
    };
});

Console.WriteLine(JsonSerializer.Serialize(rendered, jsonOptions));

internal sealed record ReplayInput(PromptSet Prompts, List<ReplayScene> Scenes, string? Language = null);
internal sealed record ReplayScene(string Id, int Day, List<GameEventRequest> Memories, List<string> History,
    List<GameEventRequest> Ballots, Dictionary<string, string> Names);
