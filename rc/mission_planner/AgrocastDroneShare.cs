// Agrocast drone share: a Mission Planner add-on.
//
// Lets the Agrocast portal's Measure / Locate use the drone's height, GPS and heading while the
// MK15's Datalink is on Bluetooth to Mission Planner (then nothing reaches the MK15 over UDP).
//
// Install once: copy this file into Mission Planner's "plugins" folder
// (normally C:\Program Files (x86)\Mission Planner\plugins) and restart Mission Planner.
// If Windows asks whether Mission Planner may use the network, click Allow.
//
// What it does, and nothing more:
//  * listens on UDP 14556 for the Agrocast Remote app on an MK15 saying "AGROCAST-MK15"
//    (it says so every 2 s, only while the portal's Measure asks for the drone's data);
//  * sends that MK15 a copy of the drone's GLOBAL_POSITION_INT and HEARTBEAT packets, exactly as
//    Mission Planner receives them, for the drone Mission Planner is showing;
//  * stops sending to an MK15 10 s after it stops asking. It never sends anything to the drone
//    and never takes commands: flying is unchanged.
// The laptop and the MK15 must be on the same Wi-Fi (e.g. the same phone hotspot). One drone
// per Wi-Fi network: every MK15 that asks gets this drone's data.
//
// Pattern from Mission Planner's own Plugins/example19-multiforward.cs.

using System;
using System.Collections.Generic;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;

namespace MissionPlanner.plugins
{
    public class AgrocastDroneShare : Plugin.Plugin
    {
        public override string Name { get; } = "Agrocast drone share";
        public override string Version { get; } = "1.0";
        public override string Author { get; } = "Agrocast Analytics";

        const int AskPort = 14556;                                  // MK15s ask here
        const string Ask = "AGROCAST-MK15";
        static readonly TimeSpan Forget = TimeSpan.FromSeconds(10);

        readonly object gate = new object();
        readonly Dictionary<IPEndPoint, DateTime> mk15s = new Dictionary<IPEndPoint, DateTime>();
        readonly List<(MAVLinkInterface port, int id)> subscriptions = new List<(MAVLinkInterface port, int id)>();
        UdpClient listener, sender;
        Thread listenThread;
        volatile bool running;

        public override bool Init()
        {
            loopratehz = 1;                                         // Loop() once a second: new links
            return true;
        }

        public override bool Loaded()
        {
            try
            {
                sender = new UdpClient();
                listener = new UdpClient();
                listener.Client.SetSocketOption(SocketOptionLevel.Socket, SocketOptionName.ReuseAddress, true);
                listener.Client.Bind(new IPEndPoint(IPAddress.Any, AskPort));
                running = true;
                listenThread = new Thread(Listen) { IsBackground = true, Name = "agrocast-drone-share" };
                listenThread.Start();
                Console.WriteLine("Agrocast drone share: waiting for an MK15 on UDP " + AskPort);
            }
            catch (Exception e)
            {
                Console.WriteLine("Agrocast drone share: can't listen on UDP " + AskPort + ": " + e.Message);
            }
            return true;
        }

        void Listen()
        {
            while (running)
            {
                try
                {
                    var from = new IPEndPoint(IPAddress.Any, 0);
                    var data = listener.Receive(ref from);
                    if (!Encoding.ASCII.GetString(data).StartsWith(Ask))
                        continue;
                    bool isNew;
                    lock (gate)
                    {
                        isNew = !mk15s.ContainsKey(from);
                        mk15s[from] = DateTime.UtcNow;
                    }
                    if (isNew)
                        Console.WriteLine("Agrocast drone share: sending the drone's position to " + from);
                }
                catch (Exception)
                {
                    if (!running)
                        break;
                    Thread.Sleep(200);
                }
            }
        }

        public override bool Loop()
        {
            try
            {
                foreach (var port in MainV2.Comports.ToArray())
                {
                    if (subscriptions.Any(s => s.port == port))
                        continue;
                    // sysid 0, compid 0: the vehicle Mission Planner is showing
                    subscriptions.Add((port, port.SubscribeToPacketType(MAVLink.MAVLINK_MSG_ID.GLOBAL_POSITION_INT, Forward, 0, 0)));
                    subscriptions.Add((port, port.SubscribeToPacketType(MAVLink.MAVLINK_MSG_ID.HEARTBEAT, Forward, 0, 0)));
                }
            }
            catch (Exception)
            {
            }
            return true;
        }

        bool Forward(MAVLink.MAVLinkMessage message)
        {
            try
            {
                IPEndPoint[] to;
                lock (gate)
                {
                    var now = DateTime.UtcNow;
                    foreach (var gone in mk15s.Where(k => now - k.Value > Forget).Select(k => k.Key).ToList())
                        mk15s.Remove(gone);
                    to = mk15s.Keys.ToArray();
                }
                var packet = message.buffer;
                if (packet == null || to.Length == 0)
                    return true;
                foreach (var mk15 in to)
                    sender.Send(packet, packet.Length, mk15);
            }
            catch (Exception)
            {
            }
            return true;                                            // let Mission Planner use it as usual
        }

        public override bool Exit()
        {
            running = false;
            try { listener?.Close(); } catch (Exception) { }
            foreach (var s in subscriptions)
            {
                try { s.port.UnSubscribeToPacketType(s.id); } catch (Exception) { }
            }
            subscriptions.Clear();
            try { sender?.Close(); } catch (Exception) { }
            return true;
        }
    }
}
