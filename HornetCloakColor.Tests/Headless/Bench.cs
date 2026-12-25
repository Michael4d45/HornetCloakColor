using System;
using System.IO;
using System.Diagnostics;
using HornetCloakColor.SSMP.Server;
using HornetCloakColor.SSMP.Client;
using Xunit;

namespace HornetCloakColor.Tests;
public class Bench
{
    [Fact]
    public void Measure()
    {
        var host = new RegressionReproTests.FakeRuntimeHost();
        var cl = new ClientAddon(host);
        var packet = new PlayerCosmeticsDeltaPacket
        {
            Flags = CosmeticsFlags.AllKnown,
            HasCustomUsernameTint = true,
            UsernameColor = new(23, 34, 45),
            Cloak = new(new(4, 5, 6), 110)
        };
        uint rev = 1;
        void Run(int n, bool churn)
        {
            for (int i = 0; i < n; i++)
            {
                var id = (ushort)(i % 64);
                packet.PlayerId = id;
                packet.Revision = rev++;
                if (churn)
                    cl.MarkPlayerConnected(id);
                cl.ApplyIncomingDelta(packet);
                if (cl.GetRemoteMapColorOrDefault(id).R != 4 || cl.GetRemoteUsernameTintOrNull(id)?.G != 34)
                    throw new Exception();
                if (churn)
                    cl.ForgetPlayer(id);
            }
        }

        foreach (bool churn in new[]
        {
            false,
            true
        }

        )
        {
            Run(100000, churn);
            for (int j = 0; j < 11; j++)
            {
                long start = GC.GetAllocatedBytesForCurrentThread();
                long t = Stopwatch.GetTimestamp();
                Run(500000, churn);
                var ns = Stopwatch.GetElapsedTime(t).TotalNanoseconds / 500000;
                long bytes = GC.GetAllocatedBytesForCurrentThread() - start;
                File.AppendAllText(Environment.GetEnvironmentVariable("HCC_RESULTS")!, $"{churn} {ns:F2} {bytes}\n");
            }
        }
    }
}
