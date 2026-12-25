using System;
using System.Globalization;

namespace HornetCloakColor.Shared
{
    /// <summary>
    /// Pure, Unity-independent 24-bit RGB color shared across Core, Protocol, Client, and headless SSMP Server.
    /// </summary>
    public readonly struct CloakColor : IEquatable<CloakColor>
    {
        public byte R { get; }
        public byte G { get; }
        public byte B { get; }

        public CloakColor(byte r, byte g, byte b)
        {
            R = r;
            G = g;
            B = b;
        }

        /// <summary>Default (no tint) — sentinel RGB(255,255,255) leaves vanilla sprite colors and shaders intact.</summary>
        public static CloakColor Default => new(255, 255, 255);

        /// <summary>Recolored white cloak (RGB 254,254,254) — visually pure white while staying distinct from the <see cref="Default"/> vanilla sentinel on the wire.</summary>
        public static CloakColor PureWhite => new(254, 254, 254);

        /// <summary>
        /// Converts this RGB color to (hue, saturation, value), each in [0, 1].
        /// Matches Unity's <c>Color.RGBToHSV</c> without any Unity runtime dependency.
        /// </summary>
        public void ToHSV(out float h, out float s, out float v)
        {
            var r = R / 255f;
            var g = G / 255f;
            var b = B / 255f;

            var max = Math.Max(r, Math.Max(g, b));
            var min = Math.Min(r, Math.Min(g, b));
            var delta = max - min;

            v = max;
            if (max <= 0f || delta <= 0f)
            {
                h = 0f;
                s = 0f;
                return;
            }

            s = delta / max;

            if (r >= max)
                h = (g - b) / delta;
            else if (g >= max)
                h = 2f + (b - r) / delta;
            else
                h = 4f + (r - g) / delta;

            h /= 6f;
            if (h < 0f)
                h += 1f;
        }

        /// <summary>
        /// Parse a color string. Accepts "#RRGGBB", "RRGGBB", or "r,g,b" (decimal 0-255).
        /// </summary>
        public static bool TryParse(string value, out CloakColor color)
        {
            color = Default;
            if (string.IsNullOrWhiteSpace(value)) return false;

            var trimmed = value.Trim();

            if (trimmed.Contains(","))
            {
                var parts = trimmed.Split(',');
                if (parts.Length != 3) return false;
                if (!byte.TryParse(parts[0].Trim(), NumberStyles.None, CultureInfo.InvariantCulture, out var r)) return false;
                if (!byte.TryParse(parts[1].Trim(), NumberStyles.None, CultureInfo.InvariantCulture, out var g)) return false;
                if (!byte.TryParse(parts[2].Trim(), NumberStyles.None, CultureInfo.InvariantCulture, out var b)) return false;
                color = new CloakColor(r, g, b);
                return true;
            }

            var offset = trimmed[0] == '#' ? 1 : 0;
            if (trimmed.Length - offset != 6) return false;

            if (!TryParseHexByte(trimmed, offset, out var r2)
                || !TryParseHexByte(trimmed, offset + 2, out var g2)
                || !TryParseHexByte(trimmed, offset + 4, out var b2))
            {
                return false;
            }

            color = new CloakColor(r2, g2, b2);
            return true;
        }

        private static bool TryParseHexByte(string text, int offset, out byte value)
        {
            var hi = HexNibble(text[offset]);
            var lo = HexNibble(text[offset + 1]);
            if (hi < 0 || lo < 0)
            {
                value = 0;
                return false;
            }

            value = (byte)((hi << 4) | lo);
            return true;
        }

        private static int HexNibble(char c)
        {
            if (c >= '0' && c <= '9') return c - '0';
            if (c >= 'A' && c <= 'F') return c - 'A' + 10;
            if (c >= 'a' && c <= 'f') return c - 'a' + 10;
            return -1;
        }

        public override string ToString() => $"#{R:X2}{G:X2}{B:X2}";

        public bool Equals(CloakColor other) => R == other.R && G == other.G && B == other.B;
        public override bool Equals(object? obj) => obj is CloakColor other && Equals(other);
        public override int GetHashCode() => (R << 16) | (G << 8) | B;

        public static bool operator ==(CloakColor a, CloakColor b) => a.Equals(b);
        public static bool operator !=(CloakColor a, CloakColor b) => !a.Equals(b);
    }
}
