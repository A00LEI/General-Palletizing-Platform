using System.Windows;

namespace Palletizing.Viewer;

public partial class App : Application
{
    protected override void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);
        if (e.Args.Contains("--self-test", StringComparer.OrdinalIgnoreCase))
        {
            try { SceneBuilder.RunSelfTest(); var window = new MainWindow(); window.Close(); Shutdown(0); }
            catch { Shutdown(1); }
            return;
        }
        new MainWindow().Show();
    }
}
