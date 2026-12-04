/* ConvenientBox GPU 实时深海光学棱镜丝绸背景（WebGL2 Fragment Shader + Canvas 2D 回退） */
(() => {
  "use strict";

  const VERT_SRC = `#version 300 es
  const vec2 POS[3] = vec2[](
    vec2(-1.0, -1.0),
    vec2( 3.0, -1.0),
    vec2(-1.0,  3.0)
  );
  void main() {
    gl_Position = vec4(POS[gl_VertexID], 0.0, 1.0);
  }`;

  const FRAG_SRC = `#version 300 es
  precision highp float;

  uniform vec2 u_resolution;
  uniform float u_time;
  uniform vec2 u_mouse;

  out vec4 outColor;

  float hash21(vec2 p) {
    p = fract(p * vec2(123.34, 456.21));
    p += dot(p, p + 45.32);
    return fract(p.x * p.y);
  }

  float noise(vec2 p) {
    vec2 i = floor(p);
    vec2 f = fract(p);
    vec2 u = f * f * (3.0 - 2.0 * f);
    float a = hash21(i);
    float b = hash21(i + vec2(1.0, 0.0));
    float c = hash21(i + vec2(0.0, 1.0));
    float d = hash21(i + vec2(1.0, 1.0));
    return mix(mix(a, b, u.x), mix(c, d, u.x), u.y);
  }

  float fbm(vec2 p) {
    float v = 0.0;
    float a = 0.5;
    mat2 rot = mat2(0.80, -0.60, 0.60, 0.80);
    for (int i = 0; i < 4; i++) {
      v += a * noise(p);
      p = rot * p * 2.02;
      a *= 0.5;
    }
    return v;
  }

  float interleavedGradientNoise(vec2 xy) {
    return fract(52.9829189 * fract(dot(xy, vec2(0.06711056, 0.00583715))));
  }

  void main() {
    vec2 uv = gl_FragCoord.xy / u_resolution;
    float minDim = min(u_resolution.x, u_resolution.y);
    vec2 p = (gl_FragCoord.xy - 0.5 * u_resolution) / minDim;

    // 斜向建筑构图坐标：丝绸主脉由左下侧边栏向上贯穿至右中上工作区
    mat2 tilt = mat2(0.913, -0.408, 0.408, 0.913);
    vec2 pt = tilt * p;

    float t = (u_time + 4.2) * 0.36;
    vec2 mousePull = (u_mouse - 0.5) * 0.28;

    // 两级 FBM 域扭曲构造多层折叠丝绸场
    vec2 q = vec2(
      fbm(pt * 1.18 + vec2(t * 0.58, -t * 0.36)),
      fbm(pt * 1.18 + vec2(5.2 - t * 0.44, 1.3 + t * 0.50))
    );

    vec2 r = vec2(
      fbm(pt * 1.72 + 2.35 * q + mousePull + vec2(1.7 + t * 0.48, 9.2 - t * 0.32)),
      fbm(pt * 1.72 + 2.35 * q - mousePull * 0.65 + vec2(8.3 - t * 0.34, 2.8 + t * 0.44))
    );

    vec2 samplePos = pt * 1.24 + 1.92 * r;
    float warpField = fbm(samplePos);
    // 有限差分估算丝绸波纹法线斜率，塑造立体受光脊与背光谷
    float warpDx = fbm(samplePos + vec2(0.035, 0.0)) - warpField;
    float warpDy = fbm(samplePos + vec2(0.0, 0.035)) - warpField;
    float specularSlope = clamp(dot(normalize(vec2(warpDx, warpDy) + vec2(0.001)), normalize(vec2(-0.55, 0.83))) * 0.5 + 0.5, 0.0, 1.0);
    float crestRelief = smoothstep(0.45, 0.92, specularSlope) * smoothstep(0.24, 0.88, warpField);

    // S 形双流光丝绸主脉
    float sCurve = pt.y + 0.24 * sin(pt.x * 2.15 + t * 0.55) - 0.14 * pt.x;
    float ribbonA = sin(sCurve * 3.15 + warpField * 5.4 + t * 1.15);
    float ribbonB = cos(sCurve * 2.35 - pt.x * 0.95 + r.x * 4.6 - t * 0.85);
    float silkPrimary = smoothstep(-0.35, 0.92, ribbonA) * smoothstep(0.18, 0.92, warpField);
    float silkSecondary = smoothstep(0.05, 0.95, ribbonB) * smoothstep(0.26, 0.88, q.y);

    // 双层锐利焦散脊线，穿透 11-12px 毛玻璃仍清晰灵动
    float causticArgA = (sCurve * 2.75 - pt.x * 0.72) + warpField * 5.8 - t * 1.02;
    float causticFineA = pow(max(0.0, 1.0 - abs(sin(causticArgA))), 6.5) * smoothstep(0.22, 0.86, q.x);

    float causticArgB = (pt.y * 2.10 + pt.x * 1.35) + r.y * 4.9 + t * 0.78;
    float causticFineB = pow(max(0.0, 1.0 - abs(cos(causticArgB))), 8.0) * smoothstep(0.32, 0.90, silkPrimary + 0.25);

    // 2 枚景深体积光核：左下极光青碧核 + 中右上钴蓝/暖琥珀棱镜核
    vec2 orb1Center = vec2(0.16 + 0.03 * sin(t * 0.7), 0.24 + 0.04 * cos(t * 0.6)) + (u_mouse - 0.5) * 0.04;
    vec2 orb2Center = vec2(0.76 + 0.04 * cos(t * 0.55), 0.72 + 0.03 * sin(t * 0.65)) - (u_mouse - 0.5) * 0.05;
    float aspect = u_resolution.x / max(u_resolution.y, 1.0);
    float orb1 = exp(-dot((uv - orb1Center) * vec2(aspect, 1.0), (uv - orb1Center) * vec2(aspect, 1.0)) * 4.8);
    float orb2 = exp(-dot((uv - orb2Center) * vec2(aspect, 1.0), (uv - orb2Center) * vec2(aspect, 1.0)) * 4.2);

    // 色板：深邃空间暗场 + 冰川钴蓝/极光青碧 + 克制暖琥珀棱镜色散
    vec3 baseAbyss = vec3(0.014, 0.026, 0.058);
    vec3 deepMarine = vec3(0.036, 0.095, 0.225);
    vec3 cobaltSilk = vec3(0.140, 0.440, 0.940);
    vec3 ceruleanTeal = vec3(0.070, 0.750, 0.790);
    vec3 champagneAmber = vec3(0.950, 0.600, 0.320);
    vec3 warmCrest = vec3(1.000, 0.840, 0.660);
    vec3 iceCrest = vec3(0.760, 0.910, 1.000);

    vec3 col = mix(baseAbyss, deepMarine, smoothstep(0.12, 0.88, warpField) * 0.92);
    col += cobaltSilk * (silkPrimary * 0.44 + crestRelief * 0.16);
    col += ceruleanTeal * (silkSecondary * 0.36 + orb1 * 0.24);

    // 棱镜色散：约 12%-15% 面积的高光波脊与右上体积光边缘呈现暖琥珀折射
    float dispersionMask = smoothstep(0.48, 0.94, r.x * 0.65 + silkPrimary * 0.55) * (0.45 + 0.55 * orb2);
    col += champagneAmber * (dispersionMask * 0.22 + orb2 * 0.12);
    col += iceCrest * (causticFineA * 0.38);
    col += mix(iceCrest, warmCrest, dispersionMask) * (causticFineB * 0.34);

    // 建筑级精密光学微网格（仅在较亮光线区域极微弱浮现，暗部保持纯粹）
    vec2 gridUv = fract(gl_FragCoord.xy / 36.0);
    vec2 gridLine = smoothstep(0.035, 0.0, gridUv) + smoothstep(0.965, 1.0, gridUv);
    float microGrid = clamp(max(gridLine.x, gridLine.y), 0.0, 1.0);
    float lightZone = smoothstep(0.14, 0.42, dot(col, vec3(0.299, 0.587, 0.114)));
    col += vec3(0.48, 0.76, 0.98) * microGrid * lightZone * 0.030;

    // 景深压暗边角 + 中心阅读区适度稳定，兼顾透光辨识度与文字对比度
    float sidebarLift = 1.0 + 0.22 * (1.0 - smoothstep(0.04, 0.30, uv.x));
    float centerCalm = 1.0 - 0.10 * smoothstep(0.22, 0.76, uv.x) * smoothstep(0.18, 0.82, uv.y) * (1.0 - smoothstep(0.68, 1.0, uv.y));
    float vignette = 1.0 - 0.20 * dot(uv - 0.5, uv - 0.5);
    col *= sidebarLift * centerCalm * vignette;
    col = clamp(col, 0.0, 1.0);

    // Interleaved Gradient Noise 抖动消除 8-bit 暗部色带条纹
    float dither = (interleavedGradientNoise(gl_FragCoord.xy) - 0.5) * (1.5 / 255.0);
    col = clamp(col + dither, 0.0, 1.0);

    outColor = vec4(col, 1.0);
  }`;

  function compileShader(gl, type, src) {
    const sh = gl.createShader(type);
    gl.shaderSource(sh, src);
    gl.compileShader(sh);
    if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
      const info = gl.getShaderInfoLog(sh) || "Shader compile error";
      gl.deleteShader(sh);
      throw new Error(info);
    }
    return sh;
  }

  function createProgram(gl, vsSrc, fsSrc) {
    const vs = compileShader(gl, gl.VERTEX_SHADER, vsSrc);
    const fs = compileShader(gl, gl.FRAGMENT_SHADER, fsSrc);
    const prog = gl.createProgram();
    gl.attachShader(prog, vs);
    gl.attachShader(prog, fs);
    gl.linkProgram(prog);
    gl.deleteShader(vs);
    gl.deleteShader(fs);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
      const info = gl.getProgramInfoLog(prog) || "Program link error";
      gl.deleteProgram(prog);
      throw new Error(info);
    }
    return prog;
  }

  function initWebGL2(canvas) {
    const gl = canvas.getContext("webgl2", {
      alpha: false,
      antialias: false,
      depth: false,
      stencil: false,
      powerPreference: "low-power",
      preserveDrawingBuffer: true,
    });
    if (!gl) return null;

    let prog;
    try {
      prog = createProgram(gl, VERT_SRC, FRAG_SRC);
    } catch (_err) {
      return null;
    }

    const vao = gl.createVertexArray();
    const uRes = gl.getUniformLocation(prog, "u_resolution");
    const uTime = gl.getUniformLocation(prog, "u_time");
    const uMouse = gl.getUniformLocation(prog, "u_mouse");

    return {
      mode: "webgl2",
      resize() {
        const dpr = Math.min(window.devicePixelRatio || 1, 1.5) * 0.9;
        const w = Math.max(320, Math.round(window.innerWidth * dpr));
        const h = Math.max(240, Math.round(window.innerHeight * dpr));
        if (canvas.width !== w || canvas.height !== h) {
          canvas.width = w;
          canvas.height = h;
        }
        gl.viewport(0, 0, canvas.width, canvas.height);
      },
      render(timeSec, mx, my) {
        gl.useProgram(prog);
        gl.bindVertexArray(vao);
        gl.uniform2f(uRes, canvas.width, canvas.height);
        gl.uniform1f(uTime, timeSec);
        gl.uniform2f(uMouse, mx, 1.0 - my);
        gl.drawArrays(gl.TRIANGLES, 0, 3);
      },
    };
  }

  function initCanvas2DFallback(canvas) {
    const ctx = canvas.getContext("2d");
    return {
      mode: "canvas2d",
      resize() {
        const dpr = Math.min(window.devicePixelRatio || 1, 1.5) * 0.8;
        canvas.width = Math.max(320, Math.round(window.innerWidth * dpr));
        canvas.height = Math.max(240, Math.round(window.innerHeight * dpr));
      },
      render(timeSec, mx, my) {
        const w = canvas.width;
        const h = canvas.height;
        const t = timeSec + 4.2;

        const baseGrad = ctx.createLinearGradient(0, 0, w, h);
        baseGrad.addColorAt(0, "#040812");
        baseGrad.addColorAt(0.55, "#091731");
        baseGrad.addColorAt(1, "#050b18");
        ctx.fillStyle = baseGrad;
        ctx.fillRect(0, 0, w, h);

        const drawOrb = (cx, cy, r, c0, c1) => {
          const g = ctx.createRadialGradient(cx, cy, 0, cx, cy, r);
          g.addColorStop(0, c0);
          g.addColorStop(1, c1);
          ctx.fillStyle = g;
          ctx.fillRect(0, 0, w, h);
        };
        drawOrb(w * (0.18 + (mx - 0.5) * 0.04), h * (0.76 + (my - 0.5) * 0.04), Math.max(w, h) * 0.52, "rgba(18, 191, 201, 0.22)", "rgba(18, 191, 201, 0)");
        drawOrb(w * (0.76 - (mx - 0.5) * 0.04), h * (0.28 - (my - 0.5) * 0.04), Math.max(w, h) * 0.46, "rgba(242, 153, 82, 0.14)", "rgba(242, 153, 82, 0)");

        const waves = [
          { baseY: 0.34, amp: 0.14, freq: 2.1, speed: 0.28, color: "rgba(36, 112, 240, 0.24)", width: h * 0.34 },
          { baseY: 0.58, amp: 0.12, freq: 1.8, speed: -0.22, color: "rgba(18, 191, 201, 0.17)", width: h * 0.26 },
          { baseY: 0.46, amp: 0.10, freq: 2.5, speed: 0.20, color: "rgba(255, 214, 168, 0.11)", width: h * 0.08 },
        ];
        waves.forEach((wv) => {
          ctx.beginPath();
          const pullY = (my - 0.5) * h * 0.08;
          for (let x = 0; x <= w; x += Math.max(8, Math.floor(w / 36))) {
            const nx = x / w;
            const y =
              h * wv.baseY +
              pullY +
              Math.sin(nx * wv.freq * Math.PI + t * wv.speed + (mx - 0.5)) * h * wv.amp;
            if (x === 0) ctx.moveTo(x, y);
            else ctx.lineTo(x, y);
          }
          ctx.strokeStyle = wv.color;
          ctx.lineWidth = wv.width;
          ctx.lineCap = "round";
          ctx.stroke();
        });
      },
    };
  }

  document.addEventListener("DOMContentLoaded", () => {
    const canvas = document.getElementById("aurora-canvas");
    if (!canvas) return;

    const renderer = initWebGL2(canvas) || initCanvas2DFallback(canvas);
    renderer.resize();

    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    let rafId = null;
    let startTs = performance.now();
    let manualTime = null;
    let targetMx = 0.35;
    let targetMy = 0.45;
    let curMx = targetMx;
    let curMy = targetMy;

    window.addEventListener("resize", () => {
      renderer.resize();
      if (reducedMotion || manualTime !== null) {
        renderer.render(manualTime !== null ? manualTime : 2.5, curMx, curMy);
      }
    });

    window.addEventListener(
      "pointermove",
      (e) => {
        if (window.innerWidth > 0 && window.innerHeight > 0) {
          targetMx = e.clientX / window.innerWidth;
          targetMy = e.clientY / window.innerHeight;
        }
      },
      { passive: true }
    );

    function frame(now) {
      curMx += (targetMx - curMx) * 0.06;
      curMy += (targetMy - curMy) * 0.06;
      const t = manualTime !== null ? manualTime : (now - startTs) / 1000.0;
      renderer.render(t, curMx, curMy);
      if (!reducedMotion && !document.hidden) {
        rafId = requestAnimationFrame(frame);
      } else {
        rafId = null;
      }
    }

    document.addEventListener("visibilitychange", () => {
      if (document.hidden && rafId !== null) {
        cancelAnimationFrame(rafId);
        rafId = null;
      } else if (!document.hidden && !reducedMotion && rafId === null) {
        rafId = requestAnimationFrame(frame);
      }
    });

    window.__CBOX_AURORA__ = {
      mode: renderer.mode,
      setTime: (sec) => {
        manualTime = sec === null ? null : Number(sec);
        renderer.render(manualTime !== null ? manualTime : (performance.now() - startTs) / 1000.0, curMx, curMy);
      },
    };

    if (reducedMotion) {
      renderer.render(2.5, curMx, curMy);
    } else {
      rafId = requestAnimationFrame(frame);
    }
  });
})();
