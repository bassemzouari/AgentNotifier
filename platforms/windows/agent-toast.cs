using System;
using System.Text.RegularExpressions;
using Windows.Data.Xml.Dom;
using Windows.UI.Notifications;

internal static class AgentToast {
    // Registered Windows PowerShell Start menu identity, verified on this host.
    private const string AppId = @"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe";
    public static int Main(string[] args) {
        if (args.Length != 3 || !Regex.IsMatch(args[0], "^[a-f0-9]{16}$")) return 2;
        if (System.Diagnostics.Process.GetCurrentProcess().SessionId == 0) return 3;
        try {
            var xml = new XmlDocument();
            xml.LoadXml("<toast><visual><binding template=\"ToastGeneric\"><text></text><text></text></binding></visual></toast>");
            var nodes = xml.GetElementsByTagName("text");
            nodes.Item(0).AppendChild(xml.CreateTextNode(args[1]));
            nodes.Item(1).AppendChild(xml.CreateTextNode(args[2]));
            var toast = new ToastNotification(xml);
            toast.Tag = args[0]; toast.Group = "aiagent";
            ToastNotificationManager.CreateToastNotifier(AppId).Show(toast);
            System.Threading.Thread.Sleep(350);
            foreach (var item in ToastNotificationManager.History.GetHistory(AppId)) {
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
