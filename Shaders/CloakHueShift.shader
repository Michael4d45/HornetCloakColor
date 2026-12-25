// Match the ColorFlash hero path, with masked HSV recoloring before lighting.
// See ColorFlashFlashMath.reconstructed.md for the game variants and blend state.
Shader "HornetCloakColor/CloakHueShift"
{
    Properties
    {
        [PerRendererData] _MainTex ("Sprite Texture", 2D) = "white" {}
        _Color ("Material Tint", Color) = (1,1,1,1)

        [Toggle(IS_CHARACTER)] _IsCharacter ("Is Character", Float) = 0
        [Toggle(IS_HERO)] _IsHero ("Is Hero", Float) = 0
        _CharacterTintColor ("Character Tint Color", Color) = (1,1,1,1)
        [Toggle(CAN_DESATURATE)] _CanDesaturate ("Can Desaturate", Float) = 0
        _Desaturation ("Desaturation", Range(-2,2)) = 0
        [Toggle(CAN_LERP_AMBIENT)] _CanLerpAmbient ("Can Lerp Ambient", Float) = 0
        _AmbientLerp ("Ambient Lerp", Range(0,1)) = 1

        // Match Sprites/Default-ColorFlash — SpriteFlash writes these via MaterialPropertyBlock.
        _FlashColor ("Flash Color", Color) = (1,1,1,1)
        _FlashAmount ("Flash Amount", Range(0, 1)) = 0.0

        _TargetHue ("Target Hue (0-1)", Range(0,1)) = 0.0
        _TargetSat ("Target Saturation Multiplier", Range(0,2)) = 1.0
        _TargetVal ("Target Value Multiplier", Range(0,2)) = 1.0

        _Strength ("Recolor Strength", Range(0,1)) = 1.0

        [NoScaleOffset] _CloakMaskTex ("Cloak Mask (greyscale / luminosity → blend weight)", 2D) = "white" {}
    }

    SubShader
    {
        Tags
        {
            "Queue"="Transparent"
            "IgnoreProjector"="True"
            "RenderType"="Transparent"
            "PreviewType"="Plane"
            "CanUseSpriteAtlas"="True"
        }

        Cull Off
        Lighting Off
        ZWrite Off
        Blend One OneMinusSrcAlpha

        Pass
        {
            CGPROGRAM
            #pragma vertex vert
            #pragma fragment frag
            // Keep runtime variants even though the bundle contains no materials.
            #pragma multi_compile_local __ IS_CHARACTER
            #pragma multi_compile_local __ IS_HERO
            #pragma multi_compile_local __ CAN_DESATURATE
            #pragma multi_compile_local __ CAN_LERP_AMBIENT
            #include "UnityCG.cginc"

            struct appdata_t
            {
                float4 vertex   : POSITION;
                float4 color    : COLOR;
                float2 texcoord : TEXCOORD0;
            };

            struct v2f
            {
                float4 vertex   : SV_POSITION;
                fixed4 color    : COLOR;
                float2 texcoord : TEXCOORD0;
            };

            sampler2D _MainTex;
            float4    _MainTex_ST;
            sampler2D _CloakMaskTex;
            fixed4    _Color;

            float4 _CharacterTintColor;
            float _HeroDesaturation; // Scene global. A material property would override it.
            float _Desaturation;
            float _AmbientLerp;
            fixed4 _FlashColor;
            float  _FlashAmount;

            float _TargetHue;
            float _TargetSat;
            float _TargetVal;
            float _Strength;

            v2f vert(appdata_t IN)
            {
                v2f OUT;
                OUT.vertex   = UnityObjectToClipPos(IN.vertex);
                OUT.texcoord = TRANSFORM_TEX(IN.texcoord, _MainTex);
                OUT.color    = IN.color * _Color;
                #if defined(IS_HERO) || defined(IS_CHARACTER)
                    OUT.color *= _CharacterTintColor;
                #endif
                return OUT;
            }

            float3 RGBtoHSV(float3 c)
            {
                float4 K = float4(0.0, -1.0/3.0, 2.0/3.0, -1.0);
                float4 p = c.g < c.b ? float4(c.bg, K.wz) : float4(c.gb, K.xy);
                float4 q = c.r < p.x ? float4(p.xyw, c.r) : float4(c.r, p.yzx);
                float d = q.x - min(q.w, q.y);
                float e = 1.0e-10;
                return float3(abs(q.z + (q.w - q.y) / (6.0 * d + e)), d / (q.x + e), q.x);
            }

            float3 HSVtoRGB(float3 c)
            {
                float4 K = float4(1.0, 2.0/3.0, 1.0/3.0, 3.0);
                float3 p = abs(frac(c.xxx + K.xyz) * 6.0 - K.www);
                return c.z * lerp(K.xxx, saturate(p - K.xxx), c.y);
            }

            float3 Desaturate(float3 rgb, float amount)
            {
                float luminance = saturate(dot(rgb, float3(0.22, 0.707, 0.071)));
                return lerp(rgb, luminance.xxx, amount);
            }

            fixed4 frag(v2f IN) : SV_Target
            {
                fixed4 tex = tex2D(_MainTex, IN.texcoord);
                float3 t = tex.rgb;

                // Cloak-only recolor (mask weight) with white-overlay unmixing.
                // Vanilla Hornet cloak has HSV saturation ~0.47; excess achromatic
                // brightness below 0.44 saturation comes from overlapping white slashes,
                // flashes, or haze. Recolor only the cloak component and add back the
                // overlay so dark cloaks preserve bright effects without pink bleed.
                float mask = tex2D(_CloakMaskTex, IN.texcoord).r * _Strength;
                float vMax = max(t.r, max(t.g, t.b));
                float vMin = min(t.r, min(t.g, t.b));
                float overlay = max(0.0, vMax - (vMax - vMin) / 0.44);
                float3 cloakRgb = max(0.0, t - overlay);

                float3 hsv = RGBtoHSV(cloakRgb);
                float3 hsvOut = float3(_TargetHue,
                                       saturate(hsv.y * _TargetSat),
                                       saturate(hsv.z * _TargetVal));
                float3 recolored = saturate(HSVtoRGB(hsvOut) + overlay);
                float3 finalRgb = lerp(t, recolored, mask);

                // Vertex / material tint (same stage as ColorFlash before flash).
                finalRgb *= IN.color.rgb;
                float alpha = tex.a * IN.color.a;

                // UNITY_LIGHTMODEL_AMBIENT already includes Unity's factor of two.
                #if defined(IS_HERO)
                    finalRgb = lerp(finalRgb, finalRgb * UNITY_LIGHTMODEL_AMBIENT.rgb, 0.4);
                    finalRgb = Desaturate(finalRgb, _HeroDesaturation);
                #elif defined(IS_CHARACTER)
                    #if defined(CAN_LERP_AMBIENT)
                        finalRgb = lerp(finalRgb, finalRgb * UNITY_LIGHTMODEL_AMBIENT.rgb, _AmbientLerp);
                    #else
                        finalRgb = lerp(finalRgb, finalRgb * UNITY_LIGHTMODEL_AMBIENT.rgb, 0.5);
                    #endif
                #endif
                #if defined(CAN_DESATURATE)
                    finalRgb = Desaturate(finalRgb, _Desaturation);
                #endif

                finalRgb = lerp(finalRgb, _FlashColor.rgb, _FlashAmount);
                return fixed4(finalRgb * alpha, alpha);
            }
            ENDCG
        }
    }
}
