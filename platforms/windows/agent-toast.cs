using System;
using System.Text.RegularExpressions;
using Windows.Data.Xml.Dom;
using Windows.UI.Notifications;

internal static class AgentToast {
    // Registered Windows PowerShell Start menu identity, verified on this host.
    private const string AppId = @"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe";
    private const string DedicatedId = "AgentNotifier.Desktop";
    private static bool ValidIdentity(string value) {
        return value == DedicatedId || Regex.IsMatch(value, @"\AAgentNotifier\.Fixture\.[a-f0-9]{32}\z");
    }
    private static XmlDocument Content(string title, string body, bool dedicated) {
        var xml = new XmlDocument();
        // Only fixed Windows-owned URI actions. Never interpolate command
        // lines, paths, prompts, or caller-supplied activation arguments.
        xml.LoadXml(dedicated
            ? "<toast activationType=\"protocol\" launch=\"ms-settings:notifications\"><visual><binding template=\"ToastGeneric\"><text></text><text></text></binding></visual><actions><action content=\"Notification settings\" arguments=\"ms-settings:notifications\" activationType=\"protocol\" /></actions></toast>"
            : "<toast><visual><binding template=\"ToastGeneric\"><text></text><text></text></binding></visual></toast>");
        var nodes = xml.GetElementsByTagName("text");
        nodes.Item(0).AppendChild(xml.CreateTextNode(title));
        nodes.Item(1).AppendChild(xml.CreateTextNode(body));
        return xml;
    }
    public static int Main(string[] args) {
        bool dedicated = args.Length == 5 && args[0] == "--identity" && ValidIdentity(args[1]);
        bool preview = args.Length == 3 && args[0] == "--preview";
        bool cleanup = args.Length == 3 && args[0] == "--remove-fixture" &&
            Regex.IsMatch(args[1], @"\AAgentNotifier\.Fixture\.[a-f0-9]{32}\z") &&
            Regex.IsMatch(args[2], @"\A[a-f0-9]{16}\z");
        if (preview) {
            Console.WriteLine(Content(args[1], args[2], true).GetXml());
            return 0;
        }
        if (System.Diagnostics.Process.GetCurrentProcess().SessionId == 0) return 3;
        try {
            if (cleanup) {
                ToastNotificationManager.History.Remove(args[2], "aiagent", args[1]);
                return 0;
            }
            if (dedicated) {
                string id = args[1];
                args = new string[] { args[2], args[3], args[4] };
                return Send(id, args, true);
            }
            return Send(AppId, args, false);
        } catch (Exception e) {
            Console.Error.WriteLine(e.GetType().Name + ": " + e.HResult);
            return 1;
        }
    }
    private static int Send(string appId, string[] args, bool dedicated) {
        if (args.Length != 3 || !Regex.IsMatch(args[0], @"\A[a-f0-9]{16}\z")) return 2;
        try {
            var xml = Content(args[1], args[2], dedicated);
            var toast = new ToastNotification(xml);
            toast.Tag = args[0]; toast.Group = "aiagent";
            ToastNotificationManager.CreateToastNotifier(appId).Show(toast);
            System.Threading.Thread.Sleep(350);
            foreach (var item in ToastNotificationManager.History.GetHistory(appId)) {
                if (item.Tag == toast.Tag && item.Group == toast.Group) {
                    Console.WriteLine("history-confirmed"); return 0;
                }
            }
            Console.WriteLine("submitted-not-in-history"); return 0;
        } catch (Exception e) {
            Console.Error.WriteLine(e.GetType().Name + ": " + e.HResult);
            return 1;
        }
    }
}
