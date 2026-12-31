// Explicit linear ↔ sRGB conversion at the Rhino/8-bit colour boundary.
// Shared contract with blender/stageloom/core/colors.py through
// protocol/color-vectors.json.

using System;
using System.Collections.Generic;
using System.Drawing;

namespace Stageloom.Core
{
    /// <summary>Explicit linear ↔ sRGB conversion at the Rhino/8-bit colour boundary.</summary>
    public static class ColorSpace
    {
        public static double LinearToSrgb(double value)
        {
            value = Math.Min(1.0, Math.Max(0.0, value));
            if (value <= 0.0031308) return 12.92 * value;
            return 1.055 * Math.Pow(value, 1.0 / 2.4) - 0.055;
        }

        public static double SrgbToLinear(double value)
        {
            value = Math.Min(1.0, Math.Max(0.0, value));
            if (value <= 0.04045) return value / 12.92;
            return Math.Pow((value + 0.055) / 1.055, 2.4);
        }

        public static Color FromLinear(IList<double> rgba)
        {
            if (rgba == null || rgba.Count < 3) return Color.White;
            int r = Channel(rgba[0]);
            int g = Channel(rgba[1]);
            int b = Channel(rgba[2]);
            int a = rgba.Count > 3 ? Alpha(rgba[3]) : 255;
            return Color.FromArgb(a, r, g, b);
        }

        public static double[] ToLinear(Color color)
        {
            return new double[]
            {
                SrgbToLinear(color.R / 255.0),
                SrgbToLinear(color.G / 255.0),
                SrgbToLinear(color.B / 255.0),
                color.A / 255.0,
            };
        }

        private static int Channel(double linear)
        {
            double srgb = LinearToSrgb(linear);
            return (int)Math.Round(srgb * 255.0);
        }

        private static int Alpha(double linear)
        {
            return (int)Math.Round(Math.Min(1.0, Math.Max(0.0, linear)) * 255.0);
        }
    }

}
