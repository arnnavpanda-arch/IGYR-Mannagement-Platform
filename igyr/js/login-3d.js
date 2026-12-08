/* IGYR Smart Platform - 3D Campus Parallax & 3D Motion Graphics Engine */
(function () {
  'use strict';

  const canvas = document.getElementById('loginBg3dCanvas');
  if (!canvas || !canvas.getContext) return;
  const ctx = canvas.getContext('2d');
  const depthLayers = Array.from(document.querySelectorAll('.bg3d-layer[data-depth]'));

  const prefersReduced =
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  let width = 0;
  let height = 0;
  let dpr = 1;
  let rafId = null;
  let running = false;

  // Interactive 3D camera & parallax state
  const camera = {
    targetYaw: 0,
    targetPitch: 0,
    yaw: 0,
    pitch: 0
  };

  // Warm upper-left sun directional light (normalized)
  const LIGHT = normalize([-0.55, -0.65, -0.52]);

  function normalize(v) {
    const len = Math.hypot(v[0], v[1], v[2]) || 1;
    return [v[0] / len, v[1] / len, v[2] / len];
  }

  function dot(a, b) {
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  }

  function cross(a, b) {
    return [
      a[1] * b[2] - a[2] * b[1],
      a[2] * b[0] - a[0] * b[2],
      a[0] * b[1] - a[1] * b[0]
    ];
  }

  function sub(a, b) {
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
  }

  function rotatePoint(p, rx, ry, rz) {
    let [x, y, z] = p;
    const cx = Math.cos(rx), sx = Math.sin(rx);
    let y1 = y * cx - z * sx;
    let z1 = y * sx + z * cx;
    y = y1; z = z1;

    const cy = Math.cos(ry), sy = Math.sin(ry);
    let x2 = x * cy + z * sy;
    let z2 = -x * sy + z * cy;
    x = x2; z = z2;

    const cz = Math.cos(rz), sz = Math.sin(rz);
    let x3 = x * cz - y * sz;
    let y3 = x * sz + y * cz;
    return [x3, y3, z];
  }

  function project(p, fov) {
    const zCam = p[2] + fov;
    if (zCam <= 40) return null;
    const scale = fov / zCam;
    return {
      x: width * 0.5 + p[0] * scale,
      y: height * 0.5 + p[1] * scale,
      z: zCam,
      scale
    };
  }

  // 3D Polyhedra Builders
  function createCubeGeometry(size) {
    const s = size;
    return {
      verts: [
        [-s, -s, -s], [s, -s, -s], [s, s, -s], [-s, s, -s],
        [-s, -s, s],  [s, -s, s],  [s, s, s],  [-s, s, s]
      ],
      faces: [
        [0, 1, 2, 3], [4, 7, 6, 5],
        [0, 4, 5, 1], [3, 2, 6, 7],
        [0, 3, 7, 4], [1, 5, 6, 2]
      ]
    };
  }

  function createOctahedronGeometry(size) {
    const s = size;
    return {
      verts: [
        [0, -s * 1.28, 0],
        [s, 0, 0], [0, 0, s], [-s, 0, 0], [0, 0, -s],
        [0, s * 1.28, 0]
      ],
      faces: [
        [0, 1, 2], [0, 2, 3], [0, 3, 4], [0, 4, 1],
        [5, 2, 1], [5, 3, 2], [5, 4, 3], [5, 1, 4]
      ]
    };
  }

  function createPrismGeometry(size) {
    const r = size;
    const h = size * 1.22;
    const verts = [];
    const faces = [];
    const sides = 6;
    for (let i = 0; i < sides; i++) {
      const a = (i / sides) * Math.PI * 2;
      verts.push([Math.cos(a) * r, -h * 0.5, Math.sin(a) * r]);
    }
    for (let i = 0; i < sides; i++) {
      const a = (i / sides) * Math.PI * 2;
      verts.push([Math.cos(a) * r, h * 0.5, Math.sin(a) * r]);
    }
    const topCap = [];
    const botCap = [];
    for (let i = 0; i < sides; i++) {
      topCap.push(i);
      botCap.unshift(sides + i);
      const next = (i + 1) % sides;
      faces.push([i, next, sides + next, sides + i]);
    }
    faces.push(topCap, botCap);
    return { verts, faces };
  }

  // Luminous 3D Glass & Royal Blue Polyhedra floating around the login card
  const shapes = [
    {
      geom: createCubeGeometry(50),
      basePos: [-0.36, -0.20, 210],
      rot: [0.45, 0.72, 0.18],
      vel: [0.0044, 0.0068, 0.0028],
      floatAmp: 18,
      floatSpeed: 0.9,
      phase: 0.3,
      palette: { r: 37, g: 99, b: 235, edge: 'rgba(255,255,255,0.88)', alpha: 0.34 }
    },
    {
      geom: createOctahedronGeometry(54),
      basePos: [0.36, -0.22, 185],
      rot: [0.32, 1.05, 0.45],
      vel: [0.0054, -0.0071, 0.0032],
      floatAmp: 22,
      floatSpeed: 1.05,
      phase: 1.4,
      palette: { r: 30, g: 64, b: 175, edge: 'rgba(255,255,255,0.9)', alpha: 0.36 }
    },
    {
      geom: createPrismGeometry(44),
      basePos: [-0.34, 0.24, 155],
      rot: [0.78, 0.24, 0.32],
      vel: [-0.0038, 0.0055, 0.0038],
      floatAmp: 16,
      floatSpeed: 0.85,
      phase: 2.3,
      palette: { r: 14, g: 165, b: 233, edge: 'rgba(255,255,255,0.88)', alpha: 0.30 }
    },
    {
      geom: createCubeGeometry(42),
      basePos: [0.35, 0.24, 205],
      rot: [0.22, 0.54, 0.85],
      vel: [0.0046, 0.0051, -0.0034],
      floatAmp: 19,
      floatSpeed: 0.96,
      phase: 3.7,
      palette: { r: 79, g: 70, b: 229, edge: 'rgba(255,255,255,0.85)', alpha: 0.32 }
    },
    {
      geom: createOctahedronGeometry(32),
      basePos: [-0.20, -0.34, 320],
      rot: [0.6, 0.4, 0.2],
      vel: [-0.006, -0.0046, 0.0048],
      floatAmp: 14,
      floatSpeed: 1.18,
      phase: 4.4,
      palette: { r: 16, g: 185, b: 129, edge: 'rgba(255,255,255,0.85)', alpha: 0.28 }
    },
    {
      geom: createCubeGeometry(30),
      basePos: [0.22, 0.33, 340],
      rot: [0.9, 0.3, 0.1],
      vel: [0.005, -0.0058, 0.004],
      floatAmp: 13,
      floatSpeed: 1.12,
      phase: 5.0,
      palette: { r: 245, g: 158, b: 11, edge: 'rgba(255,255,255,0.9)', alpha: 0.26 }
    }
  ];

  // 3D Orbital Gyroscopes (Dual-Axis Tilted Rings + Shaded Spheres)
  const orbiters = [
    {
      basePos: [-0.39, 0.01, 250],
      radius: 66,
      tiltX: 1.1,
      tiltY: 0.42,
      speed: 0.55,
      color: 'rgba(255, 255, 255, 0.72)',
      glowColor: 'rgba(37, 99, 235, 0.32)',
      nodeColor: '#2563eb'
    },
    {
      basePos: [0.40, -0.01, 240],
      radius: 72,
      tiltX: -1.05,
      tiltY: -0.48,
      speed: -0.48,
      color: 'rgba(255, 255, 255, 0.72)',
      glowColor: 'rgba(14, 165, 233, 0.32)',
      nodeColor: '#0284c7'
    }
  ];

  // 3D Depth Particles & Sunlit Bokeh Dust
  const PARTICLE_COUNT = 58;
  const particles = [];
  for (let i = 0; i < PARTICLE_COUNT; i++) {
    particles.push({
      x: (Math.random() - 0.5) * 1800,
      y: (Math.random() - 0.5) * 1050,
      z: 70 + Math.random() * 920,
      vz: -(0.65 + Math.random() * 1.05),
      r: 2.2 + Math.random() * 4.2,
      hue: i % 4 === 0 ? '#fef08a' : i % 3 === 0 ? '#ffffff' : '#38bdf8'
    });
  }

  function resize() {
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    width = window.innerWidth;
    height = window.innerHeight;
    canvas.width = Math.floor(width * dpr);
    canvas.height = Math.floor(height * dpr);
    canvas.style.width = width + 'px';
    canvas.style.height = height + 'px';
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  function updateDomParallax() {
    if (!depthLayers.length) return;
    // Apply smooth 3D transform parallax to sky/clouds/campus/trees layers
    const px = camera.yaw * 140;
    const py = camera.pitch * 110;
    const rx = (-camera.pitch * 8).toFixed(2);
    const ry = (camera.yaw * 10).toFixed(2);

    for (let i = 0; i < depthLayers.length; i++) {
      const el = depthLayers[i];
      const depth = parseFloat(el.getAttribute('data-depth')) || 0;
      const tx = (-px * (depth / 30)).toFixed(2);
      const ty = (-py * (depth / 30)).toFixed(2);
      const scale = (1.03 + depth * 0.0012).toFixed(4);
      el.style.transform = `translate3d(${tx}px, ${ty}px, 0) rotateX(${rx}deg) rotateY(${ry}deg) scale(${scale})`;
    }
  }

  function draw3DWaveGrid(t, fov) {
    // Subtle luminous 3D perspective floor mesh along the lower horizon
    const cols = 18;
    const rows = 12;
    const spacingX = Math.max(85, width * 0.095);
    const spacingZ = 85;
    const scrollZ = (t * 44) % spacingZ;
    const floorY = height * 0.30;

    const gridPts = [];
    for (let r = 0; r <= rows; r++) {
      const rowArr = [];
      const z = r * spacingZ - scrollZ + 30;
      for (let c = -cols / 2; c <= cols / 2; c++) {
        const x = c * spacingX;
        const wave =
          Math.sin(c * 0.42 + t * 1.1) * 14 +
          Math.cos((r + scrollZ / spacingZ) * 0.45 - t * 1.0) * 13;
        const worldPt = rotatePoint(
          [x, floorY + wave, z],
          camera.pitch * 0.2,
          camera.yaw * 0.25,
          0
        );
        rowArr.push(project(worldPt, fov));
      }
      gridPts.push(rowArr);
    }

    ctx.lineWidth = 1;
    for (let r = 0; r < rows; r++) {
      const depthFade = Math.max(0, 1 - r / rows);
      for (let c = 0; c < cols; c++) {
        const p0 = gridPts[r][c];
        const p1 = gridPts[r][c + 1];
        const p2 = gridPts[r + 1][c];
        if (!p0) continue;

        const alpha = (0.28 * depthFade * depthFade).toFixed(3);
        ctx.strokeStyle = `rgba(255, 255, 255, ${alpha})`;

        if (p1) {
          ctx.beginPath();
          ctx.moveTo(p0.x, p0.y);
          ctx.lineTo(p1.x, p1.y);
          ctx.stroke();
        }
        if (p2) {
          ctx.beginPath();
          ctx.moveTo(p0.x, p0.y);
          ctx.lineTo(p2.x, p2.y);
          ctx.stroke();
        }

        if (r < rows - 2 && c % 2 === 0 && r % 2 === 0) {
          ctx.fillStyle = `rgba(255, 255, 255, ${(0.45 * depthFade).toFixed(3)})`;
          ctx.beginPath();
          ctx.arc(p0.x, p0.y, Math.max(1.2, 2.6 * p0.scale), 0, Math.PI * 2);
          ctx.fill();
        }
      }
    }
  }

  function draw3DParticles(fov) {
    const projected = [];
    const moveStep = prefersReduced ? 0 : 1;

    for (let i = 0; i < particles.length; i++) {
      const p = particles[i];
      p.z += p.vz * moveStep;
      if (p.z < 45) {
        p.z = 980;
        p.x = (Math.random() - 0.5) * 1800;
        p.y = (Math.random() - 0.5) * 1050;
      }

      const camPt = rotatePoint([p.x, p.y, p.z], camera.pitch * 0.35, camera.yaw * 0.45, 0);
      const pr = project(camPt, fov);
      if (!pr) continue;
      projected.push({ pr, p, z: camPt[2] });
    }

    // Subtle luminous 3D network links between nearby floating nodes
    ctx.lineWidth = 0.9;
    for (let i = 0; i < projected.length; i++) {
      const a = projected[i];
      for (let j = i + 1; j < projected.length; j++) {
        const b = projected[j];
        const dx = a.pr.x - b.pr.x;
        const dy = a.pr.y - b.pr.y;
        const dist = Math.hypot(dx, dy);
        if (dist < 130) {
          const depthFactor = Math.min(a.pr.scale, b.pr.scale);
          const alpha = Math.min(0.28, (1 - dist / 130) * 0.28 * depthFactor);
          if (alpha > 0.02) {
            ctx.strokeStyle = `rgba(255, 255, 255, ${alpha.toFixed(3)})`;
            ctx.beginPath();
            ctx.moveTo(a.pr.x, a.pr.y);
            ctx.lineTo(b.pr.x, b.pr.y);
            ctx.stroke();
          }
        }
      }
    }

    projected.sort((a, b) => b.z - a.z);
    for (let i = 0; i < projected.length; i++) {
      const { pr, p } = projected[i];
      const radius = Math.max(1.4, p.r * pr.scale * 1.4);
      const alpha = Math.min(0.82, Math.max(0.18, pr.scale * 0.68));
      ctx.globalAlpha = alpha;
      ctx.fillStyle = p.hue;
      ctx.beginPath();
      ctx.arc(pr.x, pr.y, radius, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.globalAlpha = 1;
  }

  function draw3DOrbiters(t, fov) {
    const compact = width < 768;
    const spreadScale = compact ? 0.65 : 1;

    for (let i = 0; i < orbiters.length; i++) {
      const orb = orbiters[i];
      const cx = orb.basePos[0] * width * spreadScale;
      const cy = orb.basePos[1] * height + Math.sin(t * 0.8 + i) * 14;
      const cz = orb.basePos[2];
      const r = orb.radius * (compact ? 0.72 : 1);

      const segs = 48;
      const ringPts = [];
      for (let s = 0; s <= segs; s++) {
        const ang = (s / segs) * Math.PI * 2;
        const local = [Math.cos(ang) * r, 0, Math.sin(ang) * r];
        const tilted = rotatePoint(
          local,
          orb.tiltX + Math.sin(t * 0.4) * 0.15,
          orb.tiltY + t * orb.speed,
          0.25
        );
        const world = rotatePoint(
          [cx + tilted[0], cy + tilted[1], cz + tilted[2]],
          camera.pitch * 0.4,
          camera.yaw * 0.5,
          0
        );
        ringPts.push(project(world, fov));
      }

      // Outer subtle glow ring + crisp white highlight ring
      ctx.strokeStyle = orb.glowColor;
      ctx.lineWidth = 4.5;
      ctx.beginPath();
      let started = false;
      for (let s = 0; s < ringPts.length; s++) {
        const pt = ringPts[s];
        if (!pt) continue;
        if (!started) {
          ctx.moveTo(pt.x, pt.y);
          started = true;
        } else {
          ctx.lineTo(pt.x, pt.y);
        }
      }
      ctx.stroke();

      ctx.strokeStyle = orb.color;
      ctx.lineWidth = 1.6;
      ctx.stroke();

      // Orbiting satellite sphere
      const satLocal = rotatePoint(
        [Math.cos(t * 1.4 + i) * r, 0, Math.sin(t * 1.4 + i) * r],
        orb.tiltX + Math.sin(t * 0.4) * 0.15,
        orb.tiltY + t * orb.speed,
        0.25
      );
      const satWorld = rotatePoint(
        [cx + satLocal[0], cy + satLocal[1], cz + satLocal[2]],
        camera.pitch * 0.4,
        camera.yaw * 0.5,
        0
      );
      const satProj = project(satWorld, fov);
      if (satProj) {
        const sr = Math.max(3.5, 6.8 * satProj.scale);
        ctx.fillStyle = '#ffffff';
        ctx.beginPath();
        ctx.arc(satProj.x, satProj.y, sr + 1.5, 0, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = orb.nodeColor;
        ctx.beginPath();
        ctx.arc(satProj.x, satProj.y, sr, 0, Math.PI * 2);
        ctx.fill();
      }

      // 3D Shaded Center Sphere
      const coreWorld = rotatePoint([cx, cy, cz], camera.pitch * 0.4, camera.yaw * 0.5, 0);
      const coreProj = project(coreWorld, fov);
      if (coreProj) {
        const cr = (compact ? 14 : 20) * coreProj.scale;
        const sphereGrad = ctx.createRadialGradient(
          coreProj.x - cr * 0.34,
          coreProj.y - cr * 0.34,
          cr * 0.08,
          coreProj.x,
          coreProj.y,
          cr
        );
        sphereGrad.addColorStop(0, '#ffffff');
        sphereGrad.addColorStop(0.45, '#93c5fd');
        sphereGrad.addColorStop(1, 'rgba(30, 58, 138, 0.85)');
        ctx.fillStyle = sphereGrad;
        ctx.beginPath();
        ctx.arc(coreProj.x, coreProj.y, cr, 0, Math.PI * 2);
        ctx.fill();
      }
    }
  }

  function draw3DPolyhedra(t, fov) {
    const compact = width < 768;
    const sizeScale = compact ? 0.62 : Math.min(1.15, Math.max(0.8, width / 1280));
    const spreadScale = compact ? 0.85 : 1;

    const transformedObjects = shapes.map((sh) => {
      if (!prefersReduced) {
        sh.rot[0] += sh.vel[0];
        sh.rot[1] += sh.vel[1];
        sh.rot[2] += sh.vel[2];
      }

      const cx = sh.basePos[0] * width * spreadScale;
      const cy =
        sh.basePos[1] * height + Math.sin(t * sh.floatSpeed + sh.phase) * sh.floatAmp;
      const cz = sh.basePos[2];

      const worldVerts = sh.geom.verts.map((v) => {
        const scaled = [v[0] * sizeScale, v[1] * sizeScale, v[2] * sizeScale];
        const rv = rotatePoint(scaled, sh.rot[0], sh.rot[1], sh.rot[2]);
        return rotatePoint(
          [cx + rv[0], cy + rv[1], cz + rv[2]],
          camera.pitch * 0.45,
          camera.yaw * 0.55,
          0
        );
      });

      return { sh, worldVerts, depth: cz };
    });

    transformedObjects.sort((a, b) => b.depth - a.depth);

    for (let o = 0; o < transformedObjects.length; o++) {
      const { sh, worldVerts } = transformedObjects[o];
      const faceList = [];

      for (let f = 0; f < sh.geom.faces.length; f++) {
        const idx = sh.geom.faces[f];
        const v0 = worldVerts[idx[0]];
        const v1 = worldVerts[idx[1]];
        const v2 = worldVerts[idx[2]];

        const normal = normalize(cross(sub(v1, v0), sub(v2, v0)));
        const lightAmt = Math.max(0.15, (dot(normal, LIGHT) + 1) * 0.5);

        let avgZ = 0;
        const pts = [];
        let valid = true;
        for (let k = 0; k < idx.length; k++) {
          const p3 = worldVerts[idx[k]];
          avgZ += p3[2];
          const p2 = project(p3, fov);
          if (!p2) {
            valid = false;
            break;
          }
          pts.push(p2);
        }
        if (!valid) continue;

        faceList.push({
          pts,
          avgZ: avgZ / idx.length,
          lightAmt,
          facingCamera: normal[2] < 0.25
        });
      }

      faceList.sort((a, b) => b.avgZ - a.avgZ);

      const { r, g, b, edge, alpha } = sh.palette;
      for (let f = 0; f < faceList.length; f++) {
        const face = faceList[f];
        const shade = 0.58 + face.lightAmt * 0.55;
        const rr = Math.min(255, Math.round(r * shade + 55 * face.lightAmt));
        const gg = Math.min(255, Math.round(g * shade + 65 * face.lightAmt));
        const bb = Math.min(255, Math.round(b * shade + 55 * face.lightAmt));
        const faceAlpha = (face.facingCamera ? alpha : alpha * 0.45).toFixed(3);

        ctx.beginPath();
        ctx.moveTo(face.pts[0].x, face.pts[0].y);
        for (let k = 1; k < face.pts.length; k++) {
          ctx.lineTo(face.pts[k].x, face.pts[k].y);
        }
        ctx.closePath();

        ctx.fillStyle = `rgba(${rr}, ${gg}, ${bb}, ${faceAlpha})`;
        ctx.fill();
        ctx.strokeStyle = edge;
        ctx.lineWidth = 1.3;
        ctx.stroke();
      }
    }
  }

  function renderFrame(nowMs) {
    const t = nowMs * 0.001;
    const fov = Math.max(540, width * 0.72);

    const autoYaw = prefersReduced ? 0 : Math.sin(t * 0.35) * 0.07;
    const autoPitch = prefersReduced ? 0 : Math.cos(t * 0.28) * 0.045;
    camera.yaw += (camera.targetYaw + autoYaw - camera.yaw) * 0.06;
    camera.pitch += (camera.targetPitch + autoPitch - camera.pitch) * 0.06;

    // Clear canvas transparently so the 3D campus DOM layers shine behind it
    ctx.clearRect(0, 0, width, height);

    updateDomParallax();
    draw3DWaveGrid(t, fov);
    draw3DParticles(fov);
    draw3DOrbiters(t, fov);
    draw3DPolyhedra(t, fov);
  }

  function loop(nowMs) {
    if (!running) return;
    renderFrame(nowMs);
    rafId = window.requestAnimationFrame(loop);
  }

  function start() {
    if (running) return;
    if (prefersReduced) {
      renderFrame(1800);
      return;
    }
    running = true;
    rafId = window.requestAnimationFrame(loop);
  }

  function stop() {
    running = false;
    if (rafId !== null) {
      window.cancelAnimationFrame(rafId);
      rafId = null;
    }
  }

  function onPointerMove(e) {
    if (!width || !height) return;
    const nx = (e.clientX / width - 0.5) * 2;
    const ny = (e.clientY / height - 0.5) * 2;
    camera.targetYaw = nx * 0.24;
    camera.targetPitch = ny * 0.18;
  }

  function onPointerLeave() {
    camera.targetYaw = 0;
    camera.targetPitch = 0;
  }

  window.addEventListener('resize', () => {
    resize();
    if (prefersReduced) renderFrame(1800);
  });
  window.addEventListener('pointermove', onPointerMove, { passive: true });
  window.addEventListener('pointerleave', onPointerLeave, { passive: true });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) stop();
    else start();
  });

  resize();
  start();
})();
