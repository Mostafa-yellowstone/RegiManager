(function () {
    var dataNode = document.getElementById("office-pods");
    var canvas = document.getElementById("office-canvas");
    if (!dataNode || !canvas || !window.THREE) {
        var fallback = document.getElementById("office-fallback");
        if (fallback) fallback.hidden = false;
        return;
    }

    var pods = JSON.parse(dataNode.textContent);
    var THREE = window.THREE;
    var renderer;
    try {
        renderer = new THREE.WebGLRenderer({ canvas: canvas, antialias: true, powerPreference: "high-performance" });
    } catch (error) {
        document.getElementById("office-fallback").hidden = false;
        return;
    }

    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setClearColor(0xe6edf4, 1);
    renderer.shadowMap.enabled = true;
    if (THREE.PCFSoftShadowMap) renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    if (THREE.SRGBColorSpace) renderer.outputColorSpace = THREE.SRGBColorSpace;
    if (THREE.ACESFilmicToneMapping) {
        renderer.toneMapping = THREE.ACESFilmicToneMapping;
        renderer.toneMappingExposure = 1.06;
    }

    var scene = new THREE.Scene();
    scene.background = new THREE.Color(0xe6edf4);
    scene.fog = new THREE.FogExp2(0xe6edf4, 0.0042);

    var camera = new THREE.PerspectiveCamera(34, 1, 0.1, 280);
    var GROUND = 0.14;

    var camState = {
        yaw: 0.72,
        pitch: 0.74,
        distance: 52,
        target: new THREE.Vector3(0, 0.6, 0.5),
        goalYaw: 0.72,
        goalPitch: 0.74,
        goalDistance: 52,
        goalTarget: new THREE.Vector3(0, 0.6, 0.5)
    };

    var CAM_PRESETS = {
        overview:   { yaw: 0.72,  pitch: 0.74, distance: 52, x: 0,    y: 0.6, z: 0.5 },
        front:      { yaw: 0.04,  pitch: 0.52, distance: 44, x: 0,    y: 0.8, z: 2.0 },
        executive:  { yaw: -0.45, pitch: 0.58, distance: 26, x: 0,    y: 0.9, z: -10.5 },
        operations: { yaw: 0.92,  pitch: 0.54, distance: 24, x: -11,  y: 0.8, z: 1.5 },
        boardroom:  { yaw: -0.58, pitch: 0.52, distance: 19, x: 6.4,  y: 0.9, z: 9.6 },
        top:        { yaw: 0.0,   pitch: 1.44, distance: 58, x: 0,    y: 0.0, z: 0.0 }
    };

    var people = [];
    var selected = null;
    var hoveredPerson = null;
    var askingId = null;

    // ── Studio + Architectural Daylight Rig ────────────────────────
    var hemiLight = new THREE.HemisphereLight(0xf2f7ff, 0xc8b295, 0.98);
    scene.add(hemiLight);

    var sun = new THREE.DirectionalLight(0xfff5e4, 1.85);
    sun.position.set(-24, 32, 16);
    sun.castShadow = true;
    sun.shadow.mapSize.set(2048, 2048);
    sun.shadow.camera.near = 4;
    sun.shadow.camera.far = 96;
    sun.shadow.camera.left = -30;
    sun.shadow.camera.right = 30;
    sun.shadow.camera.top = 26;
    sun.shadow.camera.bottom = -26;
    sun.shadow.bias = -0.00035;
    sun.shadow.normalBias = 0.022;
    scene.add(sun);

    var windowFill = new THREE.DirectionalLight(0xcbe2ff, 0.72);
    windowFill.position.set(-28, 12, -2);
    scene.add(windowFill);

    var rimFill = new THREE.DirectionalLight(0xffe7cc, 0.42);
    rimFill.position.set(22, 16, -18);
    scene.add(rimFill);

    // Warm interior pools of light
    [
        [0.2, 3.6, 4.2, 0xffe6c7, 0.65, 14],
        [6.4, 3.6, 10.2, 0xfff0db, 0.6, 14],
        [-15.5, 3.2, 12.8, 0xffe8cc, 0.5, 12],
        [-0.5, 3.6, -11.4, 0xf7fbff, 0.4, 16]
    ].forEach(function (cfg) {
        var pt = new THREE.PointLight(cfg[3], cfg[4], cfg[5], 1.6);
        pt.position.set(cfg[0], cfg[1], cfg[2]);
        scene.add(pt);
    });

    // ── Material & Geometry Helpers ────────────────────────────────
    function mat(color, rough, extra) {
        var options = { color: color, roughness: rough === undefined ? 0.6 : rough };
        if (extra) {
            Object.keys(extra).forEach(function (key) { options[key] = extra[key]; });
        }
        return new THREE.MeshStandardMaterial(options);
    }

    function addMesh(parent, geometry, material, x, y, z, shadowCast, shadowRecv) {
        var mesh = new THREE.Mesh(geometry, material);
        mesh.position.set(x || 0, y || 0, z || 0);
        mesh.castShadow = shadowCast !== false;
        mesh.receiveShadow = shadowRecv !== false;
        (parent || scene).add(mesh);
        return mesh;
    }

    // Soft contact shadow texture so desks, chairs, and shoes sit firmly on the floor
    function contactShadowTexture() {
        var c = document.createElement("canvas");
        c.width = 128;
        c.height = 128;
        var ctx = c.getContext("2d");
        var g = ctx.createRadialGradient(64, 64, 6, 64, 64, 62);
        g.addColorStop(0, "rgba(15, 23, 42, 0.34)");
        g.addColorStop(0.55, "rgba(15, 23, 42, 0.14)");
        g.addColorStop(1, "rgba(15, 23, 42, 0.0)");
        ctx.fillStyle = g;
        ctx.fillRect(0, 0, 128, 128);
        return new THREE.CanvasTexture(c);
    }

    var shadowTex = contactShadowTexture();
    var shadowPlaneGeo = new THREE.PlaneGeometry(1, 1);
    var contactShadowMat = new THREE.MeshBasicMaterial({
        map: shadowTex,
        transparent: true,
        depthWrite: false
    });

    function addContactShadow(x, z, w, d) {
        var m = new THREE.Mesh(shadowPlaneGeo, contactShadowMat);
        m.rotation.x = -Math.PI / 2;
        m.position.set(x, GROUND + 0.004, z);
        m.scale.set(w, d, 1);
        scene.add(m);
        return m;
    }

    // ── Procedural PBR Wood Plank Textures ─────────────────────────
    function makeOakTextures() {
        var colorCanvas = document.createElement("canvas");
        colorCanvas.width = 512;
        colorCanvas.height = 512;
        var cCtx = colorCanvas.getContext("2d");

        var bumpCanvas = document.createElement("canvas");
        bumpCanvas.width = 512;
        bumpCanvas.height = 512;
        var bCtx = bumpCanvas.getContext("2d");

        var palette = ["#dfc194", "#d9b787", "#e6cca2", "#d4b07f", "#e3c598"];
        var planks = 8;
        var ph = 512 / planks;

        for (var i = 0; i < planks; i++) {
            var y0 = i * ph;
            cCtx.fillStyle = palette[i % palette.length];
            cCtx.fillRect(0, y0, 512, ph);

            bCtx.fillStyle = "#b8b8b8";
            bCtx.fillRect(0, y0, 512, ph);

            // Subtle wood grain fibers
            for (var g = 0; g < 18; g++) {
                var gy = y0 + ((g * 17 + i * 11) % (ph - 4)) + 2;
                cCtx.strokeStyle = g % 3 === 0 ? "rgba(130, 86, 42, 0.14)" : "rgba(255, 245, 228, 0.16)";
                cCtx.lineWidth = (g % 2) + 0.7;
                cCtx.beginPath();
                cCtx.moveTo(0, gy);
                cCtx.bezierCurveTo(160, gy + ((g % 5) - 2), 340, gy - ((g % 4) - 2), 512, gy);
                cCtx.stroke();

                bCtx.strokeStyle = "rgba(155, 155, 155, 0.35)";
                bCtx.lineWidth = 1;
                bCtx.beginPath();
                bCtx.moveTo(0, gy);
                bCtx.lineTo(512, gy);
                bCtx.stroke();
            }

            // Plank seam groove
            cCtx.fillStyle = "rgba(96, 62, 28, 0.34)";
            cCtx.fillRect(0, y0, 512, 2);
            bCtx.fillStyle = "#282828";
            bCtx.fillRect(0, y0, 512, 2.5);

            // Cross stagger joint
            var jointX = ((i * 193 + 80) % 440) + 32;
            cCtx.fillRect(jointX, y0, 2, ph);
            bCtx.fillRect(jointX, y0, 2.5, ph);
        }

        var mapTex = new THREE.CanvasTexture(colorCanvas);
        mapTex.wrapS = THREE.RepeatWrapping;
        mapTex.wrapT = THREE.RepeatWrapping;
        mapTex.repeat.set(6, 12);
        if (THREE.SRGBColorSpace) mapTex.colorSpace = THREE.SRGBColorSpace;

        var bumpTex = new THREE.CanvasTexture(bumpCanvas);
        bumpTex.wrapS = THREE.RepeatWrapping;
        bumpTex.wrapT = THREE.RepeatWrapping;
        bumpTex.repeat.set(6, 12);

        return { map: mapTex, bump: bumpTex };
    }

    function makeRugTexture(baseHex, stripeHex) {
        var c = document.createElement("canvas");
        c.width = 256;
        c.height = 256;
        var ctx = c.getContext("2d");
        ctx.fillStyle = baseHex;
        ctx.fillRect(0, 0, 256, 256);
        ctx.fillStyle = stripeHex;
        for (var y = 0; y < 256; y += 6) {
            ctx.fillRect(0, y, 256, 1);
        }
        for (var x = 0; x < 256; x += 8) {
            ctx.fillRect(x, 0, 1, 256);
        }
        var tex = new THREE.CanvasTexture(c);
        tex.wrapS = THREE.RepeatWrapping;
        tex.wrapT = THREE.RepeatWrapping;
        tex.repeat.set(4, 4);
        if (THREE.SRGBColorSpace) tex.colorSpace = THREE.SRGBColorSpace;
        return tex;
    }

    function makeMonitorTexture(variant) {
        var c = document.createElement("canvas");
        c.width = 256;
        c.height = 160;
        var ctx = c.getContext("2d");
        var accents = ["#38bdf8", "#34d399", "#a78bfa", "#f59e0b"];
        var accent = accents[variant % accents.length];

        ctx.fillStyle = "#0f172a";
        ctx.fillRect(0, 0, 256, 160);
        // Top nav
        ctx.fillStyle = "#1e293b";
        ctx.fillRect(0, 0, 256, 18);
        ctx.fillStyle = accent;
        ctx.fillRect(8, 5, 28, 7);
        // Sidebar
        ctx.fillStyle = "#172033";
        ctx.fillRect(0, 18, 42, 142);
        // Cards
        ctx.fillStyle = "#1e293b";
        ctx.fillRect(50, 26, 62, 36);
        ctx.fillRect(118, 26, 62, 36);
        ctx.fillRect(186, 26, 60, 36);
        ctx.fillStyle = accent;
        ctx.fillRect(56, 36, 36, 6);
        ctx.fillStyle = "#e2e8f0";
        ctx.fillRect(124, 36, 40, 6);
        ctx.fillRect(192, 36, 34, 6);
        // Chart/table region
        ctx.fillStyle = "#1e293b";
        ctx.fillRect(50, 70, 196, 80);
        if (variant % 2 === 0) {
            for (var b = 0; b < 7; b++) {
                var bh = 16 + ((b * 19 + variant * 13) % 44);
                ctx.fillStyle = b % 2 === 0 ? accent : "#60a5fa";
                ctx.fillRect(64 + b * 24, 138 - bh, 14, bh);
            }
        } else {
            for (var r = 0; r < 5; r++) {
                ctx.fillStyle = r === 0 ? "#334155" : "#253146";
                ctx.fillRect(58, 78 + r * 14, 180, 9);
                ctx.fillStyle = r % 2 === 0 ? accent : "#94a3b8";
                ctx.fillRect(64, 80 + r * 14, 48, 4);
            }
        }
        var tex = new THREE.CanvasTexture(c);
        if (THREE.SRGBColorSpace) tex.colorSpace = THREE.SRGBColorSpace;
        return tex;
    }

    function makeWallArtTexture(idx) {
        var c = document.createElement("canvas");
        c.width = 192;
        c.height = 128;
        var ctx = c.getContext("2d");
        ctx.fillStyle = idx % 2 ? "#f8fafc" : "#0f172a";
        ctx.fillRect(0, 0, 192, 128);
        ctx.fillStyle = idx % 2 ? "#3b82f6" : "#f59e0b";
        ctx.beginPath();
        ctx.arc(68, 64, 36, 0, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = idx % 2 ? "#0f172a" : "#38bdf8";
        ctx.fillRect(96, 26, 62, 76);
        var tex = new THREE.CanvasTexture(c);
        if (THREE.SRGBColorSpace) tex.colorSpace = THREE.SRGBColorSpace;
        return tex;
    }

    var oakTex = makeOakTextures();
    var oakFloorMat = mat(0xffffff, 0.44, { map: oakTex.map, bumpMap: oakTex.bump, bumpScale: 0.015, metalness: 0.04 });
    var walnutMat = mat(0x9a6d41, 0.48, { metalness: 0.04 });
    var deskOakMat = mat(0xe6c89e, 0.46, { metalness: 0.03 });
    var darkMetalMat = mat(0x1f242c, 0.34, { metalness: 0.65 });
    var brushedSteelMat = mat(0x94a3b8, 0.28, { metalness: 0.78 });
    var wallPlasterMat = mat(0xf4f1ec, 0.85);
    var trimMat = mat(0x2a303a, 0.55, { metalness: 0.25 });
    var glassMat = new THREE.MeshPhysicalMaterial({
        color: 0xd9ebf8,
        roughness: 0.06,
        metalness: 0.05,
        transparent: true,
        opacity: 0.22,
        reflectivity: 0.85
    });
    var frostedBandMat = mat(0xeef5fb, 0.45, { transparent: true, opacity: 0.44 });
    var officeRugMat = mat(0xffffff, 0.94, { map: makeRugTexture("#cfd6e0", "rgba(148,163,184,0.22)") });
    var loungeRugMat = mat(0xffffff, 0.94, { map: makeRugTexture("#bec8d6", "rgba(100,116,139,0.22)") });
    var screenMats = [0, 1, 2, 3].map(function (v) {
        var t = makeMonitorTexture(v);
        return mat(0xffffff, 0.2, { map: t, emissive: 0xffffff, emissiveMap: t, emissiveIntensity: 0.48 });
    });

    // ── Architectural Base & Hardwood Floor (46m x 32m) ──────────────
    var plinth = addMesh(scene, new THREE.BoxGeometry(50.0, 1.4, 36.0), mat(0x1e242c, 0.9), 0, -0.76, 0, false, true);
    plinth.castShadow = false;
    addMesh(scene, new THREE.BoxGeometry(47.2, 0.22, 33.2), mat(0x333b47, 0.65, { metalness: 0.25 }), 0, -0.02, 0, false, true);
    var mainFloor = addMesh(scene, new THREE.BoxGeometry(46.0, 0.16, 32.0), oakFloorMat, 0, 0.06, 0, false, true);
    mainFloor.castShadow = false;

    // ── Perimeter Architectural Walls & Trim ───────────────────────
    // North Back Wall (z = -16.0)
    addMesh(scene, new THREE.BoxGeometry(46.3, 3.15, 0.24), wallPlasterMat, 0, 1.65, -16.05);
    addMesh(scene, new THREE.BoxGeometry(46.3, 0.14, 0.28), trimMat, 0, 0.2, -16.02);
    // East Right Wall (x = 23.0)
    addMesh(scene, new THREE.BoxGeometry(0.24, 3.15, 32.2), wallPlasterMat, 23.05, 1.65, 0);
    addMesh(scene, new THREE.BoxGeometry(0.28, 0.14, 32.2), trimMat, 23.02, 0.2, 0);

    // Acoustic wood slat accents along North wall inside executive suites
    [-14.5, -5.2, 4.1, 13.4].forEach(function (rx) {
        for (var s = -4; s <= 4; s++) {
            addMesh(scene, new THREE.BoxGeometry(0.14, 2.55, 0.06), walnutMat, rx + s * 0.42, 1.52, -15.9, false, true);
        }
    });

    // Framed modern artwork along East wall
    [
        [-9.5, 0],
        [-2.0, 1],
        [5.0, 0]
    ].forEach(function (art) {
        addMesh(scene, new THREE.BoxGeometry(0.06, 1.25, 1.85), darkMetalMat, 22.9, 1.85, art[0]);
        addMesh(scene, new THREE.BoxGeometry(0.03, 1.12, 1.72), mat(0xffffff, 0.5, { map: makeWallArtTexture(art[1]) }), 22.87, 1.85, art[0], false, false);
    });

    // ── West Curtain Glass Wall & City Skyline (x = -23.0) ──────────
    function makeCitySkylineTexture() {
        var c = document.createElement("canvas");
        c.width = 512;
        c.height = 512;
        var ctx = c.getContext("2d");
        var sky = ctx.createLinearGradient(0, 0, 0, 512);
        sky.addColorStop(0, "#bcd6ee");
        sky.addColorStop(0.55, "#ddeaf6");
        sky.addColorStop(1, "#cbd8e6");
        ctx.fillStyle = sky;
        ctx.fillRect(0, 0, 512, 512);

        // Distant skyline silhouettes
        for (var b = 0; b < 24; b++) {
            var bw = 18 + ((b * 13) % 16);
            var bh = 120 + ((b * 79) % 240);
            var bx = b * 22;
            ctx.fillStyle = b % 3 === 0 ? "#8da3b9" : (b % 2 === 0 ? "#9db2c6" : "#7b91a8");
            ctx.fillRect(bx, 512 - bh, bw, bh);
            // Subtle sunlit building windows
            ctx.fillStyle = "rgba(255, 248, 228, 0.34)";
            for (var wy = 512 - bh + 12; wy < 495; wy += 12) {
                for (var wx = bx + 3; wx < bx + bw - 4; wx += 6) {
                    if (((wx + wy) % 3) !== 0) ctx.fillRect(wx, wy, 3, 6);
                }
            }
        }
        var tex = new THREE.CanvasTexture(c);
        if (THREE.SRGBColorSpace) tex.colorSpace = THREE.SRGBColorSpace;
        return tex;
    }

    var skylinePlane = addMesh(scene, new THREE.PlaneGeometry(36, 11), mat(0xffffff, 1, { map: makeCitySkylineTexture() }), -26.5, 3.2, 0, false, false);
    skylinePlane.rotation.y = Math.PI / 2;

    // Exterior ledge outside glass wall
    addMesh(scene, new THREE.BoxGeometry(1.4, 0.14, 32.0), mat(0x94a3b8, 0.65), -23.75, 0.08, 0, false, true);

    var westGlassGeo = new THREE.BoxGeometry(0.05, 2.65, 1.92);
    var westMullionGeo = new THREE.BoxGeometry(0.11, 3.1, 0.09);
    for (var pane = 0; pane < 16; pane++) {
        var pz = -15.0 + pane * 2.0;
        addMesh(scene, westGlassGeo, glassMat, -22.96, 1.62, pz, false, false);
        addMesh(scene, westMullionGeo, darkMetalMat, -22.96, 1.64, pz - 1.0);
    }
    addMesh(scene, westMullionGeo, darkMetalMat, -22.96, 1.64, 16.0);
    addMesh(scene, new THREE.BoxGeometry(0.18, 0.12, 32.2), darkMetalMat, -22.94, 3.14, 0);
    addMesh(scene, new THREE.BoxGeometry(0.24, 0.18, 32.2), trimMat, -22.94, 0.22, 0);

    // Timber architectural ceiling fins projecting inward from West curtain wall
    for (var fin = 0; fin < 15; fin++) {
        addMesh(scene, new THREE.BoxGeometry(4.4, 0.09, 0.18), walnutMat, -20.8, 3.18, -14.2 + fin * 2.02, true, true);
    }

    // ── Glass-Walled Office Suites (with Real Doorway Openings!) ───
    function buildGlassSuite(cx, cz, w, d, doorSide) {
        // Woven office rug
        addMesh(scene, new THREE.BoxGeometry(w - 0.35, 0.02, d - 0.35), officeRugMat, cx, GROUND + 0.01, cz, false, true);

        var postGeo = new THREE.BoxGeometry(0.09, 2.75, 0.09);
        [
            [-w / 2, -d / 2],
            [w / 2, -d / 2],
            [-w / 2, d / 2],
            [w / 2, d / 2]
        ].forEach(function (c) {
            addMesh(scene, postGeo, darkMetalMat, cx + c[0], GROUND + 1.38, cz + c[1]);
        });

        // Top transom frame rails
        addMesh(scene, new THREE.BoxGeometry(w + 0.08, 0.08, 0.08), darkMetalMat, cx, GROUND + 2.74, cz - d / 2);
        addMesh(scene, new THREE.BoxGeometry(w + 0.08, 0.08, 0.08), darkMetalMat, cx, GROUND + 2.74, cz + d / 2);
        addMesh(scene, new THREE.BoxGeometry(0.08, 0.08, d + 0.08), darkMetalMat, cx - w / 2, GROUND + 2.74, cz);
        addMesh(scene, new THREE.BoxGeometry(0.08, 0.08, d + 0.08), darkMetalMat, cx + w / 2, GROUND + 2.74, cz);

        // Helper for glass partition + frosted privacy strip + optional doorway opening
        function glassSegment(sx, sz, sw, sd, hasDoor) {
            if (!hasDoor) {
                addMesh(scene, new THREE.BoxGeometry(sw, 2.66, sd), glassMat, sx, GROUND + 1.33, sz, false, false);
                addMesh(scene, new THREE.BoxGeometry(sw + 0.005, 0.62, sd + 0.005), frostedBandMat, sx, GROUND + 1.25, sz, false, false);
                addMesh(scene, new THREE.BoxGeometry(sw, 0.06, sd + 0.03), darkMetalMat, sx, GROUND + 0.03, sz);
                return;
            }
            var doorW = 1.25;
            if (sw > sd) {
                var wingW = (sw - doorW) / 2;
                [-1, 1].forEach(function (dir) {
                    var wx = sx + dir * (doorW / 2 + wingW / 2);
                    addMesh(scene, new THREE.BoxGeometry(wingW, 2.66, sd), glassMat, wx, GROUND + 1.33, sz, false, false);
                    addMesh(scene, new THREE.BoxGeometry(wingW, 0.62, sd + 0.005), frostedBandMat, wx, GROUND + 1.25, sz, false, false);
                    addMesh(scene, new THREE.BoxGeometry(wingW, 0.06, sd + 0.03), darkMetalMat, wx, GROUND + 0.03, sz);
                    // Door jamb post
                    addMesh(scene, new THREE.BoxGeometry(0.06, 2.72, 0.07), darkMetalMat, sx + dir * (doorW / 2), GROUND + 1.36, sz);
                });
            } else {
                var wingD = (sd - doorW) / 2;
                [-1, 1].forEach(function (dir) {
                    var wz = sz + dir * (doorW / 2 + wingD / 2);
                    addMesh(scene, new THREE.BoxGeometry(sw, 2.66, wingD), glassMat, sx, GROUND + 1.33, wz, false, false);
                    addMesh(scene, new THREE.BoxGeometry(sw + 0.005, 0.62, wingD), frostedBandMat, sx, GROUND + 1.25, wz, false, false);
                    addMesh(scene, new THREE.BoxGeometry(sw + 0.03, 0.06, wingD), darkMetalMat, sx, GROUND + 0.03, wz);
                    addMesh(scene, new THREE.BoxGeometry(0.07, 2.72, 0.06), darkMetalMat, sx, GROUND + 1.36, sz + dir * (doorW / 2));
                });
            }
        }

        // Front / South glass wall
        glassSegment(cx, cz + d / 2, w, 0.04, doorSide === "south");
        // Back / North wall (only if not flush against North wall)
        if (doorSide !== "north-solid") {
            glassSegment(cx, cz - d / 2, w, 0.04, doorSide === "north");
        }
        // West & East glass walls
        glassSegment(cx - w / 2, cz, 0.04, d, doorSide === "west");
        if (doorSide !== "east-solid") {
            glassSegment(cx + w / 2, cz, 0.04, d, doorSide === "east");
        }
    }

    // Back Executive & Core Glass Suites (flush to North feature wall z = -16)
    buildGlassSuite(-14.5, -11.4, 8.4, 6.2, "south");
    buildGlassSuite(-5.2, -11.4, 8.4, 6.2, "south");
    buildGlassSuite(4.1, -11.4, 8.4, 6.2, "south");
    buildGlassSuite(13.4, -11.4, 8.4, 6.2, "south");

    // East Wing Glass Suites (L HR, M Compliance, O Tech — flush near East wall)
    buildGlassSuite(18.2, -5.0, 8.2, 5.6, "west");
    buildGlassSuite(18.2, 1.4, 8.2, 5.6, "west");
    buildGlassSuite(18.2, 7.8, 8.2, 5.6, "west");

    // Front Glass Boardroom (N Markets & Carrier Relations)
    buildGlassSuite(6.4, 10.6, 10.6, 6.8, "north");
    // Boardroom large wall-mounted KPI presentation display on glass frame / credenza
    addMesh(scene, new THREE.BoxGeometry(0.14, 1.45, 2.8), darkMetalMat, 11.6, GROUND + 1.55, 10.6);
    var tvMat = mat(0xffffff, 0.18, { map: makeMonitorTexture(0), emissive: 0xffffff, emissiveMap: makeMonitorTexture(0), emissiveIntensity: 0.55 });
    addMesh(scene, new THREE.BoxGeometry(0.04, 1.32, 2.66), tvMat, 11.51, GROUND + 1.55, 10.6, false, false);
    addMesh(scene, new THREE.BoxGeometry(0.65, 0.72, 2.6), walnutMat, 11.2, GROUND + 0.36, 10.6);

    // ── Realistic Botanical Plants (Multi-Stem + Layered Leaves) ───
    var potMat = mat(0xe7e2da, 0.72);
    var terracottaMat = mat(0xc47b59, 0.78);
    var soilMat = mat(0x2d241e, 0.96);
    var branchMat = mat(0x5c4632, 0.85);
    var leafMats = [
        mat(0x2b6e3f, 0.62),
        mat(0x3a844f, 0.58),
        mat(0x225a32, 0.68)
    ];
    var leafGeo = new THREE.SphereGeometry(0.16, 8, 7);

    function addPlant(x, z, scale, useTerra) {
        var pg = new THREE.Group();
        pg.position.set(x, GROUND, z);
        var s = scale || 1.0;
        addContactShadow(x, z, 0.78 * s, 0.78 * s);

        addMesh(pg, new THREE.CylinderGeometry(0.22 * s, 0.17 * s, 0.38 * s, 14), useTerra ? terracottaMat : potMat, 0, 0.19 * s, 0);
        addMesh(pg, new THREE.CylinderGeometry(0.20 * s, 0.20 * s, 0.04 * s, 12), soilMat, 0, 0.37 * s, 0, false, true);

        var stems = [
            [0.0, 0.0, 0.05, 0.04, 0.52],
            [-0.06, 0.05, -0.18, 0.14, 0.44],
            [0.06, -0.05, 0.18, -0.16, 0.42]
        ];
        stems.forEach(function (st, si) {
            var stem = addMesh(pg, new THREE.CylinderGeometry(0.015 * s, 0.025 * s, st[4] * s, 6), branchMat, st[0] * s, (0.36 + st[4] / 2) * s, st[1] * s);
            stem.rotation.z = st[2];
            stem.rotation.x = st[3];
            // Layered leaf clusters along each branch
            for (var l = 0; l < 4; l++) {
                var angle = (si * 2.1) + l * 1.55;
                var rad = (0.12 + l * 0.04) * s;
                var leaf = addMesh(
                    pg,
                    leafGeo,
                    leafMats[(si + l) % leafMats.length],
                    Math.cos(angle) * rad,
                    (0.56 + l * 0.10 + (si === 0 ? 0.12 : 0)) * s,
                    Math.sin(angle) * rad
                );
                leaf.scale.set(1.25 * s, 0.42 * s, 0.9 * s);
                leaf.rotation.y = -angle;
                leaf.rotation.z = 0.25;
            }
        });
        scene.add(pg);
    }

    [
        [-21.2, -13.2, 1.15, false],
        [-21.2, -5.0, 1.0, true],
        [-21.2, 3.0, 1.15, false],
        [-12.2, 4.4, 0.95, true],
        [-3.8, 10.8, 1.1, false],
        [4.8, -1.5, 0.95, true],
        [12.5, 4.5, 1.15, false],
        [12.8, 13.5, 1.0, true],
        [-10.2, -14.2, 0.9, false]
    ].forEach(function (p) { addPlant(p[0], p[1], p[2], p[3]); });

    // ── Reception Desk (-19.8, 12.2) — clean corner, no overlap ───
    addContactShadow(-19.8, 12.2, 3.2, 1.4);
    addMesh(scene, new THREE.BoxGeometry(2.6, 1.04, 0.68), walnutMat, -19.8, GROUND + 0.52, 12.2);
    addMesh(scene, new THREE.BoxGeometry(2.68, 0.08, 0.78), mat(0xf8fafc, 0.25), -19.8, GROUND + 1.06, 12.2);
    addMesh(scene, new THREE.BoxGeometry(1.4, 0.06, 0.14), mat(0x2563eb, 0.35, { emissive: 0x1d4ed8, emissiveIntensity: 0.35 }), -19.8, GROUND + 0.62, 12.56);

    // ── Kitchenette & Espresso Corner (-14.8, 13.6) ────────────────
    var cabinetColors = [0xf97316, 0xf59e0b, 0x14b8a6, 0xf43f5e];
    cabinetColors.forEach(function (color, idx) {
        var cx = -16.8 + idx * 1.12;
        addMesh(scene, new THREE.BoxGeometry(1.08, 0.92, 0.62), mat(color, 0.42), cx, GROUND + 0.46, 14.3);
        addMesh(scene, new THREE.BoxGeometry(0.03, 0.16, 0.03), brushedSteelMat, cx + 0.42, GROUND + 0.62, 13.97);
    });
    addMesh(scene, new THREE.BoxGeometry(4.65, 0.07, 0.68), mat(0xf8fafc, 0.22), -15.12, GROUND + 0.95, 14.3);
    // Espresso machine & tall stainless fridge
    addMesh(scene, new THREE.BoxGeometry(0.45, 0.44, 0.38), darkMetalMat, -16.2, GROUND + 1.2, 14.3);
    addMesh(scene, new THREE.BoxGeometry(0.14, 0.14, 0.14), brushedSteelMat, -16.2, GROUND + 1.15, 14.1);
    addMesh(scene, new THREE.BoxGeometry(0.84, 1.95, 0.74), brushedSteelMat, -18.0, GROUND + 0.98, 14.2);
    // Island bar & stools
    addContactShadow(-15.0, 12.3, 2.5, 1.5);
    addMesh(scene, new THREE.BoxGeometry(2.2, 0.95, 0.74), mat(0x0f766e, 0.45), -15.0, GROUND + 0.48, 12.3);
    addMesh(scene, new THREE.BoxGeometry(2.3, 0.07, 0.84), mat(0xf8fafc, 0.22), -15.0, GROUND + 0.98, 12.3);
    [-0.7, 0, 0.7].forEach(function (sx) {
        addMesh(scene, new THREE.CylinderGeometry(0.17, 0.17, 0.06, 12), darkMetalMat, -15.0 + sx, GROUND + 0.68, 11.65);
        addMesh(scene, new THREE.CylinderGeometry(0.03, 0.04, 0.66, 8), brushedSteelMat, -15.0 + sx, GROUND + 0.33, 11.65);
    });

    // ── Central Executive Lounge (0.2, 4.2) — clean open floor! ────
    addMesh(scene, new THREE.BoxGeometry(6.2, 0.025, 4.6), loungeRugMat, 0.2, GROUND + 0.012, 4.2, false, true);
    // Sofa
    addContactShadow(-0.6, 5.1, 2.7, 1.1);
    addMesh(scene, new THREE.BoxGeometry(2.5, 0.36, 0.92), mat(0x475569, 0.82), -0.6, GROUND + 0.24, 5.1);
    addMesh(scene, new THREE.BoxGeometry(2.5, 0.48, 0.2), mat(0x334155, 0.82), -0.6, GROUND + 0.56, 5.46);
    [-1.16, 1.16].forEach(function (ax) {
        addMesh(scene, new THREE.BoxGeometry(0.18, 0.42, 0.92), mat(0x334155, 0.82), -0.6 + ax, GROUND + 0.44, 5.1);
    });
    // Throw cushions
    [-0.95, 0.85].forEach(function (px, pi) {
        var pill = addMesh(scene, new THREE.BoxGeometry(0.36, 0.32, 0.14), mat(pi ? 0x0ea5e9 : 0xf59e0b, 0.88), -0.6 + px, GROUND + 0.52, 5.24);
        pill.rotation.z = pi ? -0.18 : 0.15;
    });
    // Lounge armchairs
    addContactShadow(1.8, 3.8, 1.1, 1.1);
    addMesh(scene, new THREE.BoxGeometry(0.88, 0.36, 0.84), mat(0x64748b, 0.82), 1.8, GROUND + 0.24, 3.8);
    addMesh(scene, new THREE.BoxGeometry(0.88, 0.46, 0.18), mat(0x475569, 0.82), 1.8, GROUND + 0.52, 4.13);
    // Round marble coffee table
    addContactShadow(-0.2, 3.5, 1.3, 1.3);
    addMesh(scene, new THREE.CylinderGeometry(0.62, 0.62, 0.05, 24), mat(0xf8fafc, 0.22), -0.2, GROUND + 0.42, 3.5);
    addMesh(scene, new THREE.CylinderGeometry(0.08, 0.24, 0.39, 14), darkMetalMat, -0.2, GROUND + 0.2, 3.5);
    // Warm floor lamp
    addMesh(scene, new THREE.CylinderGeometry(0.18, 0.18, 0.04, 14), darkMetalMat, -2.3, GROUND + 0.02, 5.3);
    addMesh(scene, new THREE.CylinderGeometry(0.025, 0.025, 1.78, 8), brushedSteelMat, -2.3, GROUND + 0.91, 5.3);
    addMesh(scene, new THREE.CylinderGeometry(0.24, 0.30, 0.34, 16), mat(0xfff4df, 0.5, { emissive: 0xffd599, emissiveIntensity: 0.45 }), -2.3, GROUND + 1.82, 5.3);

    // ── Detailed Workstation + Ergonomic Chair Builder ─────────────
    var deskTopGeo = new THREE.BoxGeometry(1.18, 0.045, 0.60);
    var pedestalGeo = new THREE.BoxGeometry(0.34, 0.54, 0.48);
    var legBarGeo = new THREE.BoxGeometry(0.045, 0.70, 0.045);
    var footGeo = new THREE.BoxGeometry(0.06, 0.03, 0.48);
    var monitorBezelGeo = new THREE.BoxGeometry(0.56, 0.33, 0.024);
    var monitorStandNeckGeo = new THREE.BoxGeometry(0.045, 0.22, 0.03);
    var monitorStandBaseGeo = new THREE.BoxGeometry(0.20, 0.015, 0.14);
    var screenPlaneGeo = new THREE.BoxGeometry(0.52, 0.29, 0.008);
    var deskMatGeo = new THREE.BoxGeometry(0.62, 0.006, 0.28);
    var keyboardGeo = new THREE.BoxGeometry(0.34, 0.014, 0.12);
    var mouseGeo = new THREE.BoxGeometry(0.055, 0.02, 0.09);
    var mugGeo = new THREE.CylinderGeometry(0.034, 0.03, 0.08, 12);
    var notebookGeo = new THREE.BoxGeometry(0.14, 0.014, 0.19);

    var chairSeatGeo = new THREE.BoxGeometry(0.46, 0.065, 0.44);
    var chairBackGeo = new THREE.BoxGeometry(0.42, 0.48, 0.045);
    var chairHeadGeo = new THREE.BoxGeometry(0.24, 0.12, 0.045);
    var chairSpineGeo = new THREE.BoxGeometry(0.055, 0.36, 0.04);
    var chairArmPostGeo = new THREE.BoxGeometry(0.03, 0.20, 0.035);
    var chairArmPadGeo = new THREE.BoxGeometry(0.055, 0.028, 0.24);
    var chairStemGeo = new THREE.CylinderGeometry(0.028, 0.032, 0.34, 10);
    var chairSpokeGeo = new THREE.BoxGeometry(0.032, 0.025, 0.26);
    var chairWheelGeo = new THREE.CylinderGeometry(0.024, 0.024, 0.024, 8);

    var fabricMat = mat(0x1f2530, 0.85);
    var meshBackMat = mat(0x2d3645, 0.72);
    var deskPadMat = mat(0x27303d, 0.85);
    var keyMat = mat(0x181c22, 0.55);
    var mugColors = [0xf8fafc, 0x0ea5e9, 0xf59e0b, 0x10b981, 0xf43f5e].map(function (c) { return mat(c, 0.3); });

    function buildWorkstation(x, z, variant, hasHeadrest) {
        // Desk centered at (x, GROUND, z - 0.48), facing +Z (person sits at z looking -Z toward monitor)
        var dx = x;
        var dz = z - 0.50;
        addContactShadow(dx, dz, 1.38, 0.82);

        addMesh(scene, deskTopGeo, deskOakMat, dx, GROUND + 0.74, dz);
        // Brushed steel legs & feet
        [-0.50, 0.50].forEach(function (lx) {
            addMesh(scene, legBarGeo, darkMetalMat, dx + lx, GROUND + 0.37, dz);
            addMesh(scene, footGeo, darkMetalMat, dx + lx, GROUND + 0.015, dz);
        });
        // Crossbar / modesty cable rail
        addMesh(scene, new THREE.BoxGeometry(1.0, 0.16, 0.025), darkMetalMat, dx, GROUND + 0.62, dz - 0.22);

        // Under-desk rolling drawer pedestal (alternating left/right)
        var pedSide = variant % 2 === 0 ? 0.38 : -0.38;
        addMesh(scene, pedestalGeo, mat(0x334155, 0.55), dx + pedSide, GROUND + 0.30, dz - 0.02);
        [0.44, 0.30, 0.16].forEach(function (py) {
            addMesh(scene, new THREE.BoxGeometry(0.12, 0.016, 0.02), brushedSteelMat, dx + pedSide, GROUND + py, dz + 0.23, false, false);
        });

        // Monitor + stand + crisp screen texture
        addMesh(scene, monitorStandBaseGeo, brushedSteelMat, dx, GROUND + 0.77, dz - 0.18);
        addMesh(scene, monitorStandNeckGeo, brushedSteelMat, dx, GROUND + 0.88, dz - 0.20);
        addMesh(scene, monitorBezelGeo, darkMetalMat, dx, GROUND + 1.03, dz - 0.17);
        var scr = addMesh(scene, screenPlaneGeo, screenMats[variant % screenMats.length], dx, GROUND + 1.03, dz - 0.155, false, false);
        scr.castShadow = false;

        // Desk mat, mechanical keyboard, mouse, coffee mug, notebook
        addMesh(scene, deskMatGeo, deskPadMat, dx + 0.03, GROUND + 0.766, dz + 0.11, false, true);
        addMesh(scene, keyboardGeo, keyMat, dx - 0.03, GROUND + 0.775, dz + 0.12);
        addMesh(scene, mouseGeo, keyMat, dx + 0.23, GROUND + 0.778, dz + 0.12);
        addMesh(scene, mugGeo, mugColors[variant % mugColors.length], dx - 0.42, GROUND + 0.80, dz + 0.08);
        if (variant % 3 !== 0) {
            var nb = addMesh(scene, notebookGeo, mat(0xf8fafc, 0.8), dx + 0.40, GROUND + 0.77, dz + 0.04);
            nb.rotation.y = 0.18;
        }

        // Ergonomic Office Chair at (x, GROUND, z)
        var chair = new THREE.Group();
        chair.position.set(x, GROUND, z + 0.04);
        addContactShadow(x, z + 0.04, 0.68, 0.68);

        addMesh(chair, chairStemGeo, brushedSteelMat, 0, 0.23, 0);
        for (var sp = 0; sp < 5; sp++) {
            var a = (sp * Math.PI * 2) / 5;
            var spoke = new THREE.Mesh(chairSpokeGeo, darkMetalMat);
            spoke.position.set(Math.sin(a) * 0.13, 0.055, Math.cos(a) * 0.13);
            spoke.rotation.y = a;
            spoke.castShadow = true;
            chair.add(spoke);

            var wheel = new THREE.Mesh(chairWheelGeo, darkMetalMat);
            wheel.rotation.z = Math.PI / 2;
            wheel.position.set(Math.sin(a) * 0.24, 0.024, Math.cos(a) * 0.24);
            chair.add(wheel);
        }

        // Cushion seat & lumbar mesh backrest (+Z is behind person!)
        addMesh(chair, chairSeatGeo, fabricMat, 0, 0.44, -0.02);
        addMesh(chair, chairSpineGeo, brushedSteelMat, 0, 0.62, 0.22);
        var back = addMesh(chair, chairBackGeo, meshBackMat, 0, 0.77, 0.20);
        back.rotation.x = 0.08;
        if (hasHeadrest) {
            var hr = addMesh(chair, chairHeadGeo, fabricMat, 0, 1.07, 0.22);
            hr.rotation.x = 0.08;
        }
        [-0.24, 0.24].forEach(function (ax) {
            addMesh(chair, chairArmPostGeo, darkMetalMat, ax, 0.54, -0.02);
            addMesh(chair, chairArmPadGeo, fabricMat, ax, 0.65, -0.04);
        });
        scene.add(chair);
    }

    // ── Ultra-Realistic Seated 3D Employee Builder ─────────────────
    var skinPaletteHex = ["#f5cbb0", "#e6b48e", "#cb8f5e", "#945a31", "#f8d8c4", "#b5774b"];
    var hairPaletteHex = [0x1c1613, 0x3b281c, 0x101012, 0x5c3a22, 0x7a5131, 0x454952];
    var shirtPaletteHex = [0xf8fafc, 0x1e3a8a, 0x334155, 0x0f766e, 0x4338ca, 0x9a3412, 0xe2e8f0, 0x047857, 0x6d28d9, 0xbe123c];
    var blazerPaletteHex = [0x1e293b, 0x27272a, 0x172554, 0x3f3f46];
    var pantsMats = [0x1e293b, 0x292d36, 0x334155, 0x4b4237].map(function (c) { return mat(c, 0.78); });
    var shoeMats = [0x18181b, 0x3b2416, 0x27272a].map(function (c) { return mat(c, 0.38, { metalness: 0.1 }); });
    var glassFrameMats = [mat(0x18181b, 0.25, { metalness: 0.7 }), mat(0xb48a48, 0.22, { metalness: 0.85 })];
    var irisMats = [mat(0x3b2718, 0.2), mat(0x254f7a, 0.2), mat(0x2e5c3e, 0.2)];
    var eyeWhiteMat = mat(0xfafafa, 0.15);
    var pupilMat = mat(0x09090b, 0.1);
    var watchMat = mat(0xcbd5e1, 0.25, { metalness: 0.85 });

    // Procedural face texture (warm skin gradient + shaded eye sockets + brows + lips)
    var faceSkinMats = skinPaletteHex.map(function (hex, sIdx) {
        var c = document.createElement("canvas");
        c.width = 128;
        c.height = 128;
        var ctx = c.getContext("2d");
        ctx.fillStyle = hex;
        ctx.fillRect(0, 0, 128, 128);

        // Soft cheek blush & natural skin tone variation
        var g = ctx.createRadialGradient(48, 72, 2, 48, 72, 16);
        g.addColorStop(0, "rgba(215, 110, 100, 0.22)");
        g.addColorStop(1, "rgba(215, 110, 100, 0)");
        ctx.fillStyle = g;
        ctx.fillRect(28, 52, 40, 40);

        var g2 = ctx.createRadialGradient(80, 72, 2, 80, 72, 16);
        g2.addColorStop(0, "rgba(215, 110, 100, 0.22)");
        g2.addColorStop(1, "rgba(215, 110, 100, 0)");
        ctx.fillStyle = g2;
        ctx.fillRect(60, 52, 40, 40);

        // Chin shadow
        ctx.fillStyle = "rgba(75, 40, 20, 0.12)";
        ctx.fillRect(0, 96, 128, 32);

        // Subtle lips (placed cleanly on UV front around x=64, y=82)
        ctx.fillStyle = sIdx === 3 ? "rgba(95, 45, 42, 0.55)" : "rgba(175, 88, 84, 0.52)";
        ctx.beginPath();
        ctx.ellipse(64, 83, 8.5, 3.2, 0, 0, Math.PI * 2);
        ctx.fill();

        var tex = new THREE.CanvasTexture(c);
        if (THREE.SRGBColorSpace) tex.colorSpace = THREE.SRGBColorSpace;
        return mat(0xffffff, 0.52, { map: tex });
    });
    var bareSkinMats = skinPaletteHex.map(function (hex) {
        return mat(hex, 0.52);
    });
    var hairMats = hairPaletteHex.map(function (c) {
        return mat(c, 0.62);
    });
    var hijabMats = [0x1e3a8a, 0x475569, 0x0f766e, 0x7c2d12, 0x312e81].map(function (c) {
        return mat(c, 0.72);
    });

    // Sculpted Torso Lathe Profile (realistic ribcage, waist, shoulders)
    var torsoPoints = [
        new THREE.Vector2(0.01, -0.22),
        new THREE.Vector2(0.135, -0.21),
        new THREE.Vector2(0.13, -0.10),
        new THREE.Vector2(0.125, -0.02),
        new THREE.Vector2(0.155, 0.11),
        new THREE.Vector2(0.165, 0.19),
        new THREE.Vector2(0.08, 0.24),
        new THREE.Vector2(0.01, 0.25)
    ];
    var sculptedTorsoGeo = new THREE.LatheGeometry(torsoPoints, 16);

    // Shared anatomical geometries
    var pelvisGeo = new THREE.BoxGeometry(0.28, 0.10, 0.21);
    var neckGeo = new THREE.CylinderGeometry(0.044, 0.052, 0.10, 12);
    var craniumGeo = new THREE.SphereGeometry(0.102, 18, 16);
    var jawGeo = new THREE.CylinderGeometry(0.072, 0.046, 0.085, 12);
    var earGeo = new THREE.SphereGeometry(0.022, 8, 8);
    var noseGeo = new THREE.ConeGeometry(0.017, 0.042, 8);
    var eyeWhiteGeo = new THREE.SphereGeometry(0.014, 10, 8);
    var irisGeo = new THREE.SphereGeometry(0.008, 8, 8);
    var pupilGeo = new THREE.SphereGeometry(0.0048, 8, 6);
    var browGeo = new THREE.BoxGeometry(0.032, 0.007, 0.012);
    var glassesRingGeo = new THREE.TorusGeometry(0.020, 0.0032, 8, 16);
    var collarWingGeo = new THREE.BoxGeometry(0.055, 0.04, 0.018);
    var lapelGeo = new THREE.BoxGeometry(0.055, 0.22, 0.025);
    var tieGeo = new THREE.BoxGeometry(0.034, 0.19, 0.015);
    var upperArmGeo = new THREE.CylinderGeometry(0.045, 0.038, 0.23, 10);
    var forearmGeo = new THREE.CylinderGeometry(0.036, 0.027, 0.22, 10);
    var elbowGeo = new THREE.SphereGeometry(0.038, 10, 8);
    var handPalmGeo = new THREE.BoxGeometry(0.046, 0.022, 0.068);
    var fingerClusterGeo = new THREE.BoxGeometry(0.042, 0.016, 0.038);
    var thighGeo = new THREE.CylinderGeometry(0.064, 0.052, 0.36, 12);
    var kneeGeo = new THREE.SphereGeometry(0.052, 10, 8);
    var shinGeo = new THREE.CylinderGeometry(0.050, 0.036, 0.37, 12);
    var shoeBodyGeo = new THREE.BoxGeometry(0.078, 0.045, 0.175);
    var shoeSoleGeo = new THREE.BoxGeometry(0.082, 0.014, 0.182);
    var shoeToeGeo = new THREE.SphereGeometry(0.039, 10, 8);

    function createHairAndHeadwear(headGroup, styleIdx, hairMat, hijabMat) {
        if (styleIdx === 7) {
            // Modest Draped Hijab
            var hood = addMesh(headGroup, new THREE.SphereGeometry(0.114, 16, 14), hijabMat, 0, 0.014, -0.012);
            hood.scale.set(1.04, 1.06, 1.08);
            var drape = addMesh(headGroup, new THREE.CylinderGeometry(0.095, 0.125, 0.16, 14), hijabMat, 0, -0.10, -0.025);
            drape.scale.set(1.12, 1.0, 0.92);
            return;
        }
        if (styleIdx === 0 || styleIdx === 1) {
            // Executive side-part or modern textured crop
            var cap = addMesh(headGroup, new THREE.SphereGeometry(0.107, 14, 12, 0, Math.PI * 2, 0, Math.PI * 0.62), hairMat, 0, 0.016, -0.01);
            cap.rotation.x = -0.22;
            var frontQuiff = addMesh(headGroup, new THREE.SphereGeometry(0.055, 10, 8), hairMat, styleIdx === 0 ? 0.02 : 0.0, 0.088, 0.052);
            frontQuiff.scale.set(1.4, 0.55, 0.9);
            var backHair = addMesh(headGroup, new THREE.BoxGeometry(0.16, 0.09, 0.06), hairMat, 0, 0.01, -0.075);
        } else if (styleIdx === 2) {
            // Tousled wavy top
            var baseCap = addMesh(headGroup, new THREE.SphereGeometry(0.108, 14, 12, 0, Math.PI * 2, 0, Math.PI * 0.64), hairMat, 0, 0.016, -0.01);
            baseCap.rotation.x = -0.25;
            [-0.04, 0, 0.04].forEach(function (wx, wi) {
                var wave = addMesh(headGroup, new THREE.SphereGeometry(0.046, 8, 8), hairMat, wx, 0.095 + (wi === 1 ? 0.01 : 0), 0.025);
                wave.scale.set(1.0, 0.72, 1.25);
            });
        } else if (styleIdx === 3 || styleIdx === 4) {
            // Bob / Long layered hair
            var crown = addMesh(headGroup, new THREE.SphereGeometry(0.11, 14, 12, 0, Math.PI * 2, 0, Math.PI * 0.66), hairMat, 0, 0.016, -0.012);
            crown.rotation.x = -0.22;
            var dropH = styleIdx === 4 ? 0.25 : 0.14;
            var backCur = addMesh(headGroup, new THREE.CylinderGeometry(0.105, 0.112, dropH, 12, 1, false, Math.PI * 0.55, Math.PI * 0.9), hairMat, 0, -dropH / 2 + 0.02, -0.015);
            backCur.scale.set(1.02, 1.0, 1.04);
            [-0.095, 0.095].forEach(function (sx) {
                var lock = addMesh(headGroup, new THREE.CapsuleGeometry(0.028, dropH * 0.65, 4, 6), hairMat, sx, -dropH * 0.28, 0.02);
                lock.rotation.z = sx > 0 ? -0.1 : 0.1;
            });
        } else if (styleIdx === 5) {
            // High bun / chignon
            var swept = addMesh(headGroup, new THREE.SphereGeometry(0.107, 14, 12, 0, Math.PI * 2, 0, Math.PI * 0.68), hairMat, 0, 0.012, -0.01);
            swept.rotation.x = -0.28;
            addMesh(headGroup, new THREE.SphereGeometry(0.056, 12, 10), hairMat, 0, 0.095, -0.088);
        } else {
            // Curly crown
            for (var k = 0; k < 9; k++) {
                var ka = (k * Math.PI * 2) / 9;
                addMesh(headGroup, new THREE.SphereGeometry(0.048, 8, 8), hairMat, Math.sin(ka) * 0.072, 0.075 + (k % 2) * 0.02, Math.cos(ka) * 0.068 - 0.015);
            }
            addMesh(headGroup, new THREE.SphereGeometry(0.108, 12, 10, 0, Math.PI * 2, 0, Math.PI * 0.62), hairMat, 0, 0.015, -0.01);
        }
    }

    function workNoteTexture(text) {
        var label = document.createElement("canvas");
        label.width = 640;
        label.height = 140;
        var ctx = label.getContext("2d");
        ctx.clearRect(0, 0, 640, 140);
        ctx.fillStyle = "rgba(15, 23, 42, 0.92)";
        ctx.beginPath();
        if (ctx.roundRect) ctx.roundRect(12, 28, 616, 88, 22);
        else ctx.rect(12, 28, 616, 88);
        ctx.fill();
        ctx.fillStyle = "#f8fafc";
        ctx.font = "600 32px system-ui, sans-serif";
        ctx.fillText(String(text || "").slice(0, 36), 36, 84);
        var tex = new THREE.CanvasTexture(label);
        if (THREE.SRGBColorSpace) tex.colorSpace = THREE.SRGBColorSpace;
        return tex;
    }

    function showWork(person, text) {
        if (!person || !person.userData.note) return;
        if (!text) {
            person.userData.note.visible = false;
            return;
        }
        if (person.userData.noteMat.map) person.userData.noteMat.map.dispose();
        person.userData.noteMat.map = workNoteTexture(text);
        person.userData.noteMat.needsUpdate = true;
        person.userData.note.visible = true;
    }

    function seatPerson(x, z, agent, seed, isLead, stand) {
        var standing = !!stand;
        if (!standing) buildWorkstation(x, z, seed, isLead);

        var personRoot = new THREE.Group();
        personRoot.position.set(x, GROUND, z + 0.03);
        // Seated people face the desk. The CEO stands facing the room.
        personRoot.rotation.y = standing ? 0 : Math.PI;

        var skinIdx = seed % faceSkinMats.length;
        var hairIdx = (seed * 3) % hairMats.length;
        var faceMat = faceSkinMats[skinIdx];
        var skinMat = bareSkinMats[skinIdx];
        var hairMat = hairMats[hairIdx];
        var pantsMat = pantsMats[seed % pantsMats.length];
        var shoeMat = shoeMats[(seed + 1) % shoeMats.length];

        var wearsBlazer = isLead || (seed % 3 === 0);
        var shirtMat = mat(shirtPaletteHex[seed % shirtPaletteHex.length], 0.56);
        var outerMat = wearsBlazer ? mat(blazerPaletteHex[seed % blazerPaletteHex.length], 0.62) : shirtMat;
        var baseShirtColor = outerMat.color.getHex();
        var rolledSleeves = !wearsBlazer && (seed % 2 === 1);
        var styleIdx = (seed * 5 + 1) % 8;
        var hasGlasses = (seed % 3 === 1);
        var hasBeard = (styleIdx <= 2) && (seed % 4 === 0);

        // Selection ring on floor (hidden unless hovered/selected/busy)
        var haloMat = new THREE.MeshBasicMaterial({
            color: 0x4f46e5,
            transparent: true,
            opacity: 0.0,
            side: THREE.DoubleSide
        });
        var halo = new THREE.Mesh(new THREE.RingGeometry(0.36, 0.44, 28), haloMat);
        halo.rotation.x = -Math.PI / 2;
        halo.position.y = 0.012;
        personRoot.add(halo);

        // ── Pelvis & Seated Legs (pointing +Z in personRoot local space, which is -Z world toward desk!) ──
        var pelvis = addMesh(personRoot, pelvisGeo, pantsMat, 0, standing ? 0.86 : 0.495, standing ? 0 : -0.02);

        [-0.088, 0.088].forEach(function (hx, sideIdx) {
            var spread = (sideIdx === 0 ? -0.012 : 0.012);
            var thigh = addMesh(
                personRoot,
                thighGeo,
                pantsMat,
                hx + spread,
                standing ? 0.64 : 0.505,
                standing ? 0.02 : 0.16
            );
            thigh.rotation.x = standing ? 0.04 : Math.PI / 2 - 0.04;
            thigh.rotation.z = sideIdx === 0 ? 0.04 : -0.04;

            addMesh(personRoot, kneeGeo, pantsMat, hx + spread * 2, standing ? 0.48 : 0.488, standing ? 0.04 : 0.34);

            var shin = addMesh(personRoot, shinGeo, pantsMat, hx + spread * 2, standing ? 0.28 : 0.285, standing ? 0.05 : 0.355);
            shin.rotation.x = standing ? 0 : 0.05;

            var shoeG = new THREE.Group();
            shoeG.position.set(hx + spread * 2, 0.032, standing ? 0.06 : 0.39);
            addMesh(shoeG, shoeSoleGeo, darkMetalMat, 0, -0.025, 0);
            addMesh(shoeG, shoeBodyGeo, shoeMat, 0, 0.0, 0);
            var toe = addMesh(shoeG, shoeToeGeo, shoeMat, 0, -0.002, 0.075);
            toe.scale.set(1.0, 0.58, 1.15);
            personRoot.add(shoeG);
        });

        // ── Upper Body Pivot (for subtle breathing & leaning forward) ──
        var upperBody = new THREE.Group();
        upperBody.position.set(0, standing ? 0.90 : 0.53, standing ? 0 : -0.03);
        upperBody.rotation.x = standing ? 0.02 : 0.08;
        personRoot.add(upperBody);

        var torso = addMesh(upperBody, sculptedTorsoGeo, outerMat, 0, 0.24, 0);
        torso.scale.set(1.12, 1.0, 0.78);

        // Shirt V-front + Collar + optional Tie / Lapels / Lanyard
        addMesh(upperBody, new THREE.BoxGeometry(0.085, 0.18, 0.045), shirtMat, 0, 0.36, 0.095);
        [-1, 1].forEach(function (side) {
            var cw = addMesh(upperBody, collarWingGeo, shirtMat, side * 0.038, 0.46, 0.075);
            cw.rotation.z = side * -0.45;
            cw.rotation.y = side * 0.25;
            if (wearsBlazer) {
                var lap = addMesh(upperBody, lapelGeo, outerMat, side * 0.055, 0.35, 0.11);
                lap.rotation.z = side * -0.18;
            }
        });
        if (wearsBlazer && styleIdx <= 2) {
            addMesh(upperBody, tieGeo, mat(0x991b1b, 0.45), 0, 0.32, 0.122);
        }

        // ── Neck & Detailed Head Group ─────────────────────────────
        var neck = addMesh(upperBody, neckGeo, skinMat, 0, 0.50, 0.01);
        var headGroup = new THREE.Group();
        headGroup.position.set(0, 0.615, 0.025);
        upperBody.add(headGroup);

        // Cranium (face texture rotated so front aligns +Z)
        var cranium = addMesh(headGroup, craniumGeo, faceMat, 0, 0.01, 0);
        cranium.rotation.y = -Math.PI / 2;
        cranium.scale.set(0.95, 1.06, 0.92);

        // Tapered Jaw / Chin + subtle 3D lips
        var jaw = addMesh(headGroup, jawGeo, skinMat, 0, -0.052, 0.010);
        jaw.scale.set(0.92, 1.0, 0.86);
        var lips = addMesh(headGroup, new THREE.SphereGeometry(0.018, 10, 6), mat(0xb4635c, 0.45), 0, -0.042, 0.084, false, false);
        lips.scale.set(1.35, 0.36, 0.55);

        if (hasBeard) {
            var beard = addMesh(headGroup, new THREE.CylinderGeometry(0.074, 0.048, 0.072, 12), hairMat, 0, -0.056, 0.018);
            beard.scale.set(0.98, 1.0, 0.92);
        }

        // Sculpted 3D Nose
        var nose = addMesh(headGroup, noseGeo, skinMat, 0, -0.008, 0.098);
        nose.rotation.x = 0.45;

        // Ears
        [-0.094, 0.094].forEach(function (ex) {
            var ear = addMesh(headGroup, earGeo, skinMat, ex, -0.004, -0.005);
            ear.scale.set(0.55, 1.15, 0.85);
        });

        // 3D Eyes + Iris + Pupil + Eyebrows
        var irisMat = irisMats[seed % irisMats.length];
        [-0.034, 0.034].forEach(function (ex) {
            var ew = addMesh(headGroup, eyeWhiteGeo, eyeWhiteMat, ex, 0.012, 0.086, false, false);
            ew.scale.set(1.0, 0.78, 0.65);
            addMesh(headGroup, irisGeo, irisMat, ex, 0.012, 0.093, false, false);
            addMesh(headGroup, pupilGeo, pupilMat, ex, 0.012, 0.097, false, false);
            var br = addMesh(headGroup, browGeo, hairMat, ex, 0.035, 0.088, false, false);
            br.rotation.z = ex > 0 ? -0.08 : 0.08;
        });

        if (hasGlasses) {
            var gfMat = glassFrameMats[seed % glassFrameMats.length];
            [-0.035, 0.035].forEach(function (ex) {
                addMesh(headGroup, glassesRingGeo, gfMat, ex, 0.012, 0.104, false, false);
            });
            addMesh(headGroup, new THREE.BoxGeometry(0.032, 0.004, 0.004), gfMat, 0, 0.015, 0.105, false, false);
        }

        createHairAndHeadwear(headGroup, styleIdx, hairMat, hijabMats[seed % hijabMats.length]);

        // ── Articulated Arms Resting Forward on Keyboard & Mouse ───
        var forearmMeshes = [];
        [-1, 1].forEach(function (side) {
            // Note: personRoot is rotated PI around Y, so local +X is person's left side (keyboard) and local -X is right side (mouse).
            var shoulderPivot = new THREE.Group();
            shoulderPivot.position.set(side * 0.195, 0.42, 0.0);
            // Upper arm angles slightly forward (+Z) and comfortably down toward armrest height
            shoulderPivot.rotation.x = standing ? 0.15 : -0.26;
            shoulderPivot.rotation.z = side * (standing ? 0.16 : 0.10);
            upperBody.add(shoulderPivot);

            addMesh(shoulderPivot, upperArmGeo, outerMat, 0, -0.11, 0);
            addMesh(shoulderPivot, elbowGeo, rolledSleeves ? skinMat : outerMat, 0, -0.225, 0);

            var elbowPivot = new THREE.Group();
            elbowPivot.position.set(0, -0.225, 0);
            // Bent forward and pitched slightly upward so forearms clear the desk edge & hover on keyboard/mouse
            elbowPivot.rotation.x = standing ? -0.18 : -1.46;
            elbowPivot.rotation.z = standing ? 0 : (side > 0 ? -0.26 : 0.05);
            shoulderPivot.add(elbowPivot);

            var faMat = rolledSleeves ? skinMat : outerMat;
            addMesh(elbowPivot, forearmGeo, faMat, 0, -0.11, 0);

            // Wrist cuff / Watch on left wrist (local side === 1)
            if (!rolledSleeves) {
                addMesh(elbowPivot, new THREE.CylinderGeometry(0.030, 0.029, 0.032, 10), shirtMat, 0, -0.20, 0);
            }
            if (side === 1) {
                addMesh(elbowPivot, new THREE.CylinderGeometry(0.032, 0.032, 0.018, 10), watchMat, 0, -0.19, 0);
            }

            // Sculpted Hand (palm + fingers) hovering cleanly at keyboard / mouse
            var handGroup = new THREE.Group();
            handGroup.position.set(0, -0.24, 0.01);
            handGroup.rotation.x = standing ? 0.3 : 1.62;
            addMesh(handGroup, handPalmGeo, skinMat, 0, 0, 0);
            addMesh(handGroup, fingerClusterGeo, skinMat, 0, -0.004, 0.046);
            elbowPivot.add(handGroup);

            forearmMeshes.push(elbowPivot);
        });

        // Target camera anchor for zoom-to-person
        var focusAnchor = new THREE.Vector3(x, GROUND + (standing ? 1.5 : 1.05), z - 0.15);

        personRoot.userData = {
            agent: agent,
            podCode: "",
            podName: "",
            upperBody: upperBody,
            headGroup: headGroup,
            forearms: forearmMeshes,
            haloMat: haloMat,
            torsoMat: outerMat,
            baseColor: baseShirtColor,
            focusAnchor: focusAnchor,
            animPhase: (seed * 1.37) % (Math.PI * 2),
            typeSpeed: 5.5 + (seed % 5) * 0.9,
            standing: standing
        };

        var noteMat = new THREE.SpriteMaterial({ transparent: true, depthTest: false });
        var note = new THREE.Sprite(noteMat);
        note.position.set(0, standing ? 2.05 : 1.72, 0);
        note.scale.set(1.45, 0.32, 1);
        note.visible = false;
        personRoot.add(note);
        personRoot.userData.note = note;
        personRoot.userData.noteMat = noteMat;

        scene.add(personRoot);
        people.push(personRoot);
        return personRoot;
    }

    function addCarrierPlate(x, z, name) {
        var label = String(name || "").replace(/\s+insurance agent$/i, "").slice(0, 22);
        var canvas = document.createElement("canvas");
        canvas.width = 512;
        canvas.height = 128;
        var ctx = canvas.getContext("2d");
        ctx.fillStyle = "#0f172a";
        ctx.fillRect(0, 0, 512, 128);
        ctx.fillStyle = "#38bdf8";
        ctx.fillRect(0, 0, 512, 8);
        ctx.fillStyle = "#f8fafc";
        ctx.font = "700 52px system-ui, sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(label, 256, 70);
        var tex = new THREE.CanvasTexture(canvas);
        if (THREE.SRGBColorSpace) tex.colorSpace = THREE.SRGBColorSpace;
        var plate = new THREE.Mesh(
            new THREE.BoxGeometry(0.52, 0.13, 0.02),
            mat(0xffffff, 0.4, { map: tex })
        );
        plate.position.set(x, GROUND + 0.86, z - 0.28);
        scene.add(plate);
    }

    // ── Pod Signage & Employee Seating ─────────────────────────────
    var podSigns = [];
    pods.forEach(function (pod) {
        var label = document.createElement("canvas");
        label.width = 420;
        label.height = 76;
        var ctx = label.getContext("2d");

        // Crisp pill badge signage
        ctx.fillStyle = "rgba(15, 23, 42, 0.88)";
        ctx.beginPath();
        if (ctx.roundRect) {
            ctx.roundRect(6, 8, 408, 58, 16);
        } else {
            ctx.rect(6, 8, 408, 58);
        }
        ctx.fill();
        ctx.strokeStyle = "rgba(148, 163, 184, 0.45)";
        ctx.lineWidth = 2;
        ctx.stroke();

        ctx.fillStyle = "#38bdf8";
        ctx.font = "800 24px system-ui, -apple-system, sans-serif";
        ctx.fillText(pod.code, 24, 46);

        ctx.fillStyle = "#f8fafc";
        ctx.font = "700 22px system-ui, -apple-system, sans-serif";
        ctx.fillText(pod.name.slice(0, 22), 56, 46);

        var tex = new THREE.CanvasTexture(label);
        if (THREE.SRGBColorSpace) tex.colorSpace = THREE.SRGBColorSpace;
        var sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, transparent: true, depthTest: true }));
        sprite.position.set(pod.code === "N" ? 6.4 : pod.x, pod.code === "N" ? 3.45 : 3.25, pod.code === "N" ? 8.05 : pod.z);
        sprite.scale.set(3.4, 0.62, 1);
        scene.add(sprite);
        podSigns.push(sprite);

        var carriers = [];
        var staff = [];
        pod.agents.forEach(function (agent) {
            if (agent.carrier) carriers.push(agent);
            else staff.push(agent);
        });

        function placePerson(agent, sx, sz, index) {
            var seed = index * 7 + pod.code.charCodeAt(0) * 13 + agent.id;
            agent.podCode = pod.code;
            agent.podName = pod.name;
            var person = seatPerson(sx, sz, agent, seed, index === 0);
            person.userData.podCode = pod.code;
            person.userData.podName = pod.name;
            if (agent.carrier) addCarrierPlate(sx, sz, agent.name);
        }

        if (pod.code === "N") {
            // Same 3-across grid as the other departments, centered in the Markets room.
            // Three in front, three directly behind, anyone left centered on the next row.
            var seated = staff.slice(0, 3).concat(carriers, staff.slice(3));
            var count = seated.length;
            var cols = Math.min(3, count);
            var colPitch = 1.72;
            var rowPitch = 1.95;
            var centerX = 6.4;
            var centerZ = 10.55;
            seated.forEach(function (agent, index) {
                var row = Math.floor(index / cols);
                var rowStart = row * cols;
                var inThisRow = Math.min(cols, count - rowStart);
                var column = index - rowStart;
                var sx = centerX + (column - (inThisRow - 1) / 2) * colPitch;
                var rowCount = Math.ceil(count / cols);
                var sz = centerZ + (row - (rowCount - 1) / 2) * rowPitch;
                placePerson(agent, sx, sz, index);
            });
            return;
        }

        staff.concat(carriers).forEach(function (agent, index) {
            var count = pod.agents.length;
            var cols = Math.min(3, count);
            var column = index % 3;
            var row = Math.floor(index / 3);
            var colPitch = 1.46;
            var rowPitch = 1.72;
            var rowCount = Math.ceil(count / 3);
            var sx = pod.x + (column - (cols - 1) / 2) * colPitch;
            var sz = pod.z + (row - (rowCount - 1) / 2) * rowPitch + 0.25;
            placePerson(agent, sx, sz, index);
        });
    });

    var ceo = {
        id: "ceo",
        ceo: true,
        name: "CEO",
        role: "Chief Executive",
        responsibility: "Stands in the middle, listens, and walks you to the right person.",
        ask_url: ""
    };
    var ceoPerson = seatPerson(0.2, 1.5, ceo, 3, true, true);

    var handoffPacket = new THREE.Mesh(
        new THREE.BoxGeometry(0.34, 0.2, 0.05),
        mat(0xf8fafc, 0.35)
    );
    handoffPacket.visible = false;
    scene.add(handoffPacket);
    var relayWorkerId = null;
    var relaySpokenId = 0;

    // ── Responsive Resize & Damped Camera Controls ─────────────────
    function resize() {
        var width = canvas.clientWidth || canvas.parentElement.clientWidth || 800;
        var height = canvas.clientHeight || canvas.parentElement.clientHeight || 680;
        renderer.setSize(width, height, false);
        camera.aspect = width / Math.max(1, height);
        camera.updateProjectionMatrix();
    }

    function applyCamera(dt) {
        var k = 1 - Math.exp(-9.5 * dt);
        camState.goalPitch = Math.max(0.22, Math.min(1.46, camState.goalPitch));
        camState.goalDistance = Math.max(6.5, Math.min(86, camState.goalDistance));
        camState.goalTarget.x = Math.max(-24, Math.min(24, camState.goalTarget.x));
        camState.goalTarget.z = Math.max(-18, Math.min(18, camState.goalTarget.z));
        camState.goalTarget.y = Math.max(0.2, Math.min(3.0, camState.goalTarget.y));

        camState.yaw += (camState.goalYaw - camState.yaw) * k;
        camState.pitch += (camState.goalPitch - camState.pitch) * k;
        camState.distance += (camState.goalDistance - camState.distance) * k;
        camState.target.lerp(camState.goalTarget, k);

        camera.position.set(
            camState.target.x + Math.sin(camState.yaw) * Math.cos(camState.pitch) * camState.distance,
            camState.target.y + Math.sin(camState.pitch) * camState.distance,
            camState.target.z + Math.cos(camState.yaw) * Math.cos(camState.pitch) * camState.distance
        );
        camera.lookAt(camState.target);
    }

    // Orbit (left drag), Pan (right drag or Shift+drag), Zoom (wheel)
    var dragMode = null; // "orbit" | "pan"
    var moved = false;
    var lastX = 0;
    var lastY = 0;

    canvas.addEventListener("contextmenu", function (e) { e.preventDefault(); });

    canvas.addEventListener("pointerdown", function (event) {
        dragMode = (event.button === 2 || event.shiftKey) ? "pan" : "orbit";
        moved = false;
        lastX = event.clientX;
        lastY = event.clientY;
        canvas.setPointerCapture(event.pointerId);
    });

    canvas.addEventListener("pointerup", function () { dragMode = null; });
    canvas.addEventListener("pointercancel", function () { dragMode = null; });

    var raycaster = new THREE.Raycaster();
    var pointer = new THREE.Vector2();
    var hoverTip = document.getElementById("office-hover-tip");
    var hoverName = document.getElementById("office-hover-name");
    var hoverRole = document.getElementById("office-hover-role");

    function agentFrom(object) {
        var node = object;
        while (node) {
            if (node.userData && node.userData.agent) return node;
            node = node.parent;
        }
        return null;
    }

    canvas.addEventListener("pointermove", function (event) {
        var rect = canvas.getBoundingClientRect();
        if (dragMode) {
            var dx = event.clientX - lastX;
            var dy = event.clientY - lastY;
            if (Math.abs(dx) + Math.abs(dy) > 4) moved = true;
            if (dragMode === "orbit") {
                camState.goalYaw -= dx * 0.0065;
                camState.goalPitch += dy * 0.0048;
            } else {
                var panScale = camState.distance * 0.0014;
                var rightX = Math.cos(camState.yaw);
                var rightZ = -Math.sin(camState.yaw);
                var fwdX = -Math.sin(camState.yaw);
                var fwdZ = -Math.cos(camState.yaw);
                camState.goalTarget.x -= (rightX * dx - fwdX * dy) * panScale;
                camState.goalTarget.z -= (rightZ * dx - fwdZ * dy) * panScale;
            }
            lastX = event.clientX;
            lastY = event.clientY;
            if (hoverTip) hoverTip.hidden = true;
            return;
        }

        // Hover raycast for live employee tooltip
        pointer.x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
        pointer.y = -((event.clientY - rect.top) / rect.height) * 2 + 1;
        raycaster.setFromCamera(pointer, camera);
        var hits = raycaster.intersectObjects(people, true);
        var hitGroup = hits.length ? agentFrom(hits[0].object) : null;
        hoveredPerson = hitGroup;
        canvas.style.cursor = hitGroup ? "pointer" : "grab";
        if (hoverTip && hoverName && hoverRole) {
            if (hitGroup) {
                hoverName.textContent = hitGroup.userData.agent.name;
                hoverRole.textContent = hitGroup.userData.podCode + " · " + (hitGroup.userData.agent.role || hitGroup.userData.podName);
                hoverTip.style.left = (event.clientX - rect.left) + "px";
                hoverTip.style.top = (event.clientY - rect.top) + "px";
                hoverTip.hidden = false;
            } else {
                hoverTip.hidden = true;
            }
        }
    });

    canvas.addEventListener("pointerleave", function () {
        hoveredPerson = null;
        if (hoverTip) hoverTip.hidden = true;
    });

    canvas.addEventListener("wheel", function (event) {
        event.preventDefault();
        camState.goalDistance += event.deltaY * 0.022;
    }, { passive: false });

    // Camera Presets HUD
    document.querySelectorAll("[data-cam-preset]").forEach(function (btn) {
        btn.addEventListener("click", function () {
            var key = btn.getAttribute("data-cam-preset");
            var preset = CAM_PRESETS[key];
            if (!preset) return;
            camState.goalYaw = preset.yaw;
            camState.goalPitch = preset.pitch;
            camState.goalDistance = preset.distance;
            camState.goalTarget.set(preset.x, preset.y, preset.z);
            document.querySelectorAll("[data-cam-preset]").forEach(function (b) { b.classList.remove("is-active"); });
            btn.classList.add("is-active");
        });
    });

    // ── Selection, Roster, Voice & Ask Wiring ──────────────────────
    var nameNode = document.getElementById("office-agent-name");
    var roleNode = document.getElementById("office-agent-role");
    var metaNode = document.getElementById("office-agent-meta");
    var focusBtn = document.getElementById("office-focus");
    var form = document.getElementById("office-ask");
    var answer = document.getElementById("office-answer");
    var message = document.getElementById("office-message");
    var talk = document.getElementById("office-talk");
    var voiceNote = document.getElementById("office-voice");
    var floorWrap = document.getElementById("office-floor");
    var fullscreenButton = document.getElementById("office-fullscreen");
    var onCall = false;
    var speakReply = false;
    var speaking = false;
    var recognition = null;

    function findPersonGroup(agentId) {
        for (var i = 0; i < people.length; i++) {
            if (people[i].userData.agent.id === agentId) return people[i];
        }
        return null;
    }

    function focusOnPerson(personGroup) {
        if (!personGroup) return;
        camState.goalTarget.copy(personGroup.userData.focusAnchor);
        camState.goalDistance = 7.6;
        camState.goalPitch = 0.42;
        camState.goalYaw = 0.35;
        document.querySelectorAll("[data-cam-preset]").forEach(function (b) { b.classList.remove("is-active"); });
    }

    function selectAgent(agent, shouldFocus) {
        selected = agent;
        nameNode.textContent = agent.name;
        roleNode.textContent = [agent.role, agent.responsibility].filter(Boolean).join(". ");
        var grp = findPersonGroup(agent.id);
        if (metaNode) {
            if (agent.rate) {
                metaNode.textContent = agent.rate;
                metaNode.hidden = false;
            } else if (grp && grp.userData.podCode) {
                metaNode.textContent = grp.userData.podCode + " · " + grp.userData.podName;
                metaNode.hidden = false;
            } else {
                metaNode.hidden = true;
            }
        }
        if (focusBtn) focusBtn.hidden = !grp;
        form.hidden = false;
        answer.hidden = true;
        if (onCall && voiceNote) {
            voiceNote.hidden = false;
            voiceNote.textContent = "On a call with " + agent.name + ". Speak when you're ready.";
        }
        if (shouldFocus && grp) focusOnPerson(grp);
    }

    if (focusBtn) {
        focusBtn.addEventListener("click", function () {
            if (!selected) return;
            focusOnPerson(findPersonGroup(selected.id));
        });
    }

    canvas.addEventListener("click", function (event) {
        var rect = canvas.getBoundingClientRect();
        pointer.x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
        pointer.y = -((event.clientY - rect.top) / rect.height) * 2 + 1;
        raycaster.setFromCamera(pointer, camera);
        var hits = raycaster.intersectObjects(people, true);
        if (moved || !hits.length) return;
        var group = agentFrom(hits[0].object);
        if (group) selectAgent(group.userData.agent, false);
    });

    canvas.addEventListener("dblclick", function (event) {
        var rect = canvas.getBoundingClientRect();
        pointer.x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
        pointer.y = -((event.clientY - rect.top) / rect.height) * 2 + 1;
        raycaster.setFromCamera(pointer, camera);
        var hits = raycaster.intersectObjects(people, true);
        if (!hits.length) return;
        var group = agentFrom(hits[0].object);
        if (group) selectAgent(group.userData.agent, true);
    });

    document.querySelectorAll("[data-pick]").forEach(function (button) {
        button.addEventListener("click", function () {
            var id = Number(button.getAttribute("data-pick"));
            pods.forEach(function (pod) {
                pod.agents.forEach(function (agent) {
                    if (agent.id === id) selectAgent(agent, true);
                });
            });
        });
    });

    var englishVoice = null;
    function pickEnglishVoice() {
        if (!window.speechSynthesis) return;
        var voices = window.speechSynthesis.getVoices() || [];
        englishVoice = null;
        for (var i = 0; i < voices.length; i++) {
            if (/^en(-|_)/i.test(voices[i].lang || "")) {
                englishVoice = voices[i];
                if (/en-US/i.test(voices[i].lang || "")) break;
            }
        }
    }
    if (window.speechSynthesis) {
        pickEnglishVoice();
        window.speechSynthesis.addEventListener("voiceschanged", pickEnglishVoice);
    }

    var speakSerial = 0;
    var askSerial = 0;
    var lastSpoken = "";
    var lastHeard = "";
    var lastHeardAt = 0;
    var phase = "idle";
    var micTimer = null;

    function normalizeSpeech(text) {
        return String(text || "").toLowerCase().replace(/[^a-z0-9 ]+/g, " ").replace(/\s+/g, " ").trim();
    }

    function isEcho(text) {
        var heard = normalizeSpeech(text);
        var spoken = normalizeSpeech(lastSpoken);
        if (!heard || !spoken) return false;
        if (heard === spoken || spoken.indexOf(heard) !== -1) return true;
        if (heard.indexOf(spoken) !== -1 && heard.length < spoken.length + 8) return true;
        var spokenSet = {};
        spoken.split(" ").forEach(function (word) { if (word.length > 2) spokenSet[word] = 1; });
        var words = heard.split(" ").filter(function (word) { return word.length > 2; });
        if (words.length < 2) return false;
        var hits = 0;
        var extra = 0;
        words.forEach(function (word) {
            if (spokenSet[word]) hits += 1;
            else extra += 1;
        });
        return hits / words.length >= 0.8 && extra <= 1;
    }

    function cutSpeech() {
        speakSerial += 1;
        speechQueue = [];
        speechPlaying = false;
        speaking = false;
        if (window.speechSynthesis) {
            try { window.speechSynthesis.cancel(); } catch (error) { /* already quiet */ }
        }
    }

    function mentioned(text, word) {
        if (word.indexOf(" ") !== -1 || word.indexOf("-") !== -1) return text.indexOf(word) !== -1;
        return new RegExp("\\b" + word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "\\b", "i").test(text);
    }

    function stopMic() {
        if (micTimer) {
            clearTimeout(micTimer);
            micTimer = null;
        }
        if (!recognition) return;
        try { recognition.stop(); } catch (error) { /* already stopped */ }
    }

    function armMic() {
        if (!onCall || phase === "idle" || !recognition) return;
        if (micTimer) return;
        try {
            recognition.start();
        } catch (error) {
            micTimer = setTimeout(function () {
                micTimer = null;
                if (!onCall || phase === "idle" || !recognition) return;
                try { recognition.start(); } catch (again) { /* already listening */ }
            }, 60);
        }
    }

    function doneTalking() {
        speaking = false;
        phase = onCall ? "listen" : "idle";
        armMic();
    }

    var speechQueue = [];
    var speechPlaying = false;

    function speechIdle() {
        speechPlaying = false;
        speaking = false;
        if (speechQueue.length) {
            pumpSpeech();
            return;
        }
        if (askingId) {
            phase = "busy";
            return;
        }
        doneTalking();
    }

    function pumpSpeech() {
        if (speechPlaying || !speechQueue.length) {
            if (!speechPlaying && !speechQueue.length) speechIdle();
            return;
        }
        var item = speechQueue.shift();
        var line = String(item.text || "").replace(/\s+/g, " ").trim().slice(0, 420);
        if (!line) {
            if (item.onDone) item.onDone();
            pumpSpeech();
            return;
        }
        speechPlaying = true;
        speaking = true;
        phase = "talk";
        lastSpoken = line;
        speakSerial += 1;
        var serial = speakSerial;
        if (!window.speechSynthesis) {
            speechPlaying = false;
            speaking = false;
            if (item.onDone) item.onDone();
            pumpSpeech();
            return;
        }
        var utter = new SpeechSynthesisUtterance(line);
        utter.lang = "en-US";
        utter.rate = 1;
        utter.volume = 1;
        if (englishVoice) utter.voice = englishVoice;
        var finished = false;
        var finish = function () {
            if (finished || serial !== speakSerial) return;
            finished = true;
            if (item.onDone) item.onDone();
            speechIdle();
        };
        utter.onend = finish;
        utter.onerror = finish;
        window.speechSynthesis.resume();
        window.speechSynthesis.speak(utter);
        if (onCall) armMic();
    }

    function spokenAnswer(text) {
        var chunk = String(text || "").replace(/^Open-source engine[^\n]*\n?/i, "");
        var office = chunk.indexOf("From this office");
        if (office > 0) chunk = chunk.slice(0, office);
        var roleAt = chunk.search(/\nI'm /);
        if (roleAt > 0) chunk = chunk.slice(0, roleAt);
        chunk = chunk.replace(/ACTION:\s*\S[^\n]*/gi, "");
        chunk = chunk.replace(/\s+/g, " ").trim();
        return chunk.slice(0, 420) || "Working on it";
    }

    function speak(text, onDone) {
        speechQueue.push({ text: text, onDone: onDone || null });
        if (phase !== "talk") phase = "talk";
        pumpSpeech();
    }

    function walkCeoToward(person) {
        if (!ceoPerson || !person || person === ceoPerson) return;
        ceoPerson.userData.walkTo = new THREE.Vector3(
            person.position.x + 0.9,
            ceoPerson.position.y,
            person.position.z + 1.05
        );
    }

    function everyAgent() {
        var list = [];
        pods.forEach(function (pod) {
            pod.agents.forEach(function (agent) { list.push(agent); });
        });
        return list;
    }

    var DEPT_WORDS = [
        { code: "G", words: ["tlc", "taxi", "medallion", "for-hire"] },
        { code: "H", words: ["dmv", "psb", "registration", "plate", "title", "mv-82", "mv82"] },
        { code: "K", words: ["finance", "financial", "accounting", "accountant", "payment", "commission", "expense", "bank", "refund", "money"] },
        { code: "C", words: ["marketing", "seo", "social", "campaign", "content"] },
        { code: "L", words: ["hr", "human", "hire", "hiring", "recruiting", "training", "attendance", "onboarding"] },
        { code: "J", words: ["renewal", "claim", "claims", "retention"] },
        { code: "M", words: ["compliance", "license", "audit", "quality"] },
        { code: "O", words: ["technology", "tech", "computer", "automation", "system", "server", "bug"] },
        { code: "D", words: ["customer", "intake", "reception", "caller", "support"] },
        { code: "F", words: ["commercial", "underwriting"] },
        { code: "E", words: ["auto", "car", "vehicle", "home", "renters", "condo", "personal"] },
        { code: "N", words: ["market", "markets", "carrier", "quote"] },
        { code: "B", words: ["sale", "sales", "lead", "follow"] },
        { code: "I", words: ["policy", "endorsement", "certificate"] },
        { code: "A", words: ["executive", "coo", "report", "owner", "overview"] }
    ];

    function findCarrier(said) {
        var hints = [
            { re: /\bprogressive\b/, name: "progressive" },
            { re: /\bnational general\b|\bnational\b/, name: "national general" },
            { re: /\bnyaip\b|\baip\b/, name: "nyaip" }
        ];
        var peopleAgents = everyAgent();
        for (var i = 0; i < hints.length; i++) {
            if (!hints[i].re.test(said)) continue;
            for (var j = 0; j < peopleAgents.length; j++) {
                if (String(peopleAgents[j].name || "").toLowerCase().indexOf(hints[i].name) !== -1) {
                    return peopleAgents[j];
                }
            }
        }
        return null;
    }

    var DEPT_SKIP = {
        operations: 1, relations: 1, lines: 1, management: 1, administration: 1,
        development: 1, data: 1, and: 1, the: 1, for: 1, agent: 1, assistant: 1
    };

    function bestInDepartment(code, said) {
        var best = null;
        var bestScore = -1;
        everyAgent().forEach(function (agent) {
            if (agent.podCode !== code || agent.carrier) return;
            var hay = (agent.name + " " + agent.role + " " + (agent.responsibility || "")).toLowerCase();
            var score = 1;
            said.split(/\s+/).forEach(function (word) {
                if (word.length > 2 && hay.indexOf(word) !== -1) score += 4;
            });
            if (score > bestScore) {
                best = agent;
                bestScore = score;
            }
        });
        if (best) return best;
        var fallback = null;
        everyAgent().forEach(function (agent) {
            if (!fallback && agent.podCode === code) fallback = agent;
        });
        return fallback;
    }

    function financeTopic(said) {
        return /\b(finance|financial|accounting|accountant|payment|payments|commission|expense|expenses|premium|premiums|unearned|refund|profit|net)\b/.test(said);
    }

    function financeLead() {
        var lead = null;
        everyAgent().forEach(function (agent) {
            if (agent.podCode !== "K" || agent.carrier) return;
            if (String(agent.role || "").toLowerCase().indexOf("financial reporting") !== -1) lead = agent;
        });
        return lead;
    }

    function booksTopic(said) {
        return /\b(commission|payment|payments|expense|expenses|profit|refund|unearned|statement|statements|inactive|accounting|accountant|net|year|20\d{2})\b/.test(said);
    }

    function quoteDeskTopic(said) {
        return /\b(quote|quotes|quoting|rate|rates|indicative|driver|drivers|vehicle|vehicles|coverage|mvr|clue)\b/.test(said);
    }

    function carrierQuoteTurn(said) {
        if (!findCarrier(said)) return false;
        if (quoteDeskTopic(said)) return true;
        return /\bpremiums?\b/.test(said) && !booksTopic(said);
    }

    function explicitSwitch(said) {
        if (/\b(go to|talk to|take me to|connect me|switch to)\b/.test(said)) return true;
        if (carrierQuoteTurn(said)) return true;
        var trimmed = said.replace(/[^a-z0-9\s]/g, " ").replace(/\s+/g, " ").trim();
        return /^(the )?(finance|financial|accounting|dmv|psb|tlc|sales|marketing|hr|compliance|markets|market|carrier|carriers)( department| desk| boss)?$/.test(trimmed);
    }

    function routeAgent(text) {
        var said = String(text || "").toLowerCase();
        if (selected && !selected.ceo && !explicitSwitch(said)) return selected;
        if (carrierQuoteTurn(said)) return findCarrier(said);
        if (financeTopic(said)) {
            var finance = financeLead() || bestInDepartment("K", said);
            if (finance) return finance;
        }
        var carrier = findCarrier(said);
        if (carrier) return carrier;
        var dept = "";
        var deptScore = 0;
        pods.forEach(function (pod) {
            var score = 0;
            String(pod.name || "").toLowerCase().split(/[^a-z0-9]+/).forEach(function (word) {
                if (word.length > 2 && !DEPT_SKIP[word] && mentioned(said, word)) score += 12 + word.length;
            });
            if (score > deptScore) {
                deptScore = score;
                dept = pod.code;
            }
        });
        DEPT_WORDS.forEach(function (row) {
            var score = 0;
            row.words.forEach(function (word) {
                if (mentioned(said, word)) score += 12 + word.length;
            });
            if (score > deptScore) {
                deptScore = score;
                dept = row.code;
            }
        });
        if (dept) return bestInDepartment(dept, said);
        var named = null;
        var generic = { agent: 1, insurance: 1, clerk: 1, assistant: 1, the: 1, and: 1, for: 1, general: 1 };
        everyAgent().forEach(function (agent) {
            var name = String(agent.name || "").toLowerCase();
            if (name.length > 3 && said.indexOf(name) !== -1) named = agent;
            name.split(/\s+/).forEach(function (part) {
                if (part.length > 3 && !generic[part] && mentioned(said, part)) named = agent;
            });
        });
        if (named) return named;
        if (selected && !selected.ceo) return selected;
        return null;
    }

    var greeted = false;

    function openVoiceChannel() {
        if (onCall) return;
        onCall = true;
        phase = "talk";
        if (talk) {
            talk.setAttribute("aria-pressed", "true");
            talk.textContent = "End voice channel";
        }
        if (voiceNote) {
            voiceNote.hidden = false;
            voiceNote.textContent = "Listening. Say it once.";
        }
        phase = "listen";
        armMic();
        if (!greeted) {
            greeted = true;
            speak("How can I help you?");
        }
    }

    if (talk && (window.SpeechRecognition || window.webkitSpeechRecognition)) {
        var SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
        recognition = new SpeechRecognition();
        recognition.lang = "en-US";
        recognition.continuous = true;
        recognition.interimResults = true;
        recognition.onresult = function (event) {
            if (!onCall || phase === "idle") return;
            var result = event.results[event.results.length - 1];
            if (!result) return;
            var said = String(result[0].transcript || "").trim();
            if (!said || isEcho(said)) return;
            if (!result.isFinal) {
                if (voiceNote) {
                    voiceNote.hidden = false;
                    voiceNote.textContent = "Hearing: " + said;
                }
                return;
            }
            if (speechPlaying) {
                var extra = normalizeSpeech(said).split(" ").filter(function (word) {
                    return word.length > 2 && normalizeSpeech(lastSpoken).indexOf(word) === -1;
                });
                var command = /^(stop|wait|wrong|again|hold on|finance|dmv|psb|tlc)$/.test(normalizeSpeech(said));
                if (!command && extra.length < 2) return;
            }
            if (/^(stop|wait|wrong|again|hold on)$/.test(normalizeSpeech(said))) {
                cutSpeech();
                askSerial += 1;
                askingId = null;
                phase = "listen";
                armMic();
                if (voiceNote) voiceNote.textContent = "Stopped. Ask again.";
                return;
            }
            var now = Date.now();
            var heardKey = said.toLowerCase();
            if (now - lastHeardAt < 2000 && (heardKey === lastHeard || heardKey.indexOf(lastHeard) === 0 || lastHeard.indexOf(heardKey) === 0)) return;
            lastHeard = heardKey;
            lastHeardAt = now;
            phase = "busy";
            message.value = said;
            speakReply = true;
            if (voiceNote) {
                voiceNote.hidden = false;
                voiceNote.textContent = "Heard: " + said;
            }
            if (form.requestSubmit) form.requestSubmit();
            else form.dispatchEvent(new Event("submit", { cancelable: true }));
        };
        recognition.onerror = function (event) {
            if (!voiceNote) return;
            voiceNote.hidden = false;
            if (event.error === "not-allowed") {
                onCall = false;
                talk.textContent = "Voice channel";
                talk.setAttribute("aria-pressed", "false");
                voiceNote.textContent = "The browser blocked the microphone. Allow it, or type the request.";
            } else if (event.error !== "no-speech" && event.error !== "aborted") {
                voiceNote.textContent = "The microphone did not catch that. Try again, or type it.";
            }
        };
        recognition.onend = function () {
            if (!onCall || phase === "idle") return;
            setTimeout(function () {
                if (!onCall || phase === "idle") return;
                armMic();
            }, 40);
        };
        talk.addEventListener("click", function () {
            if (onCall) {
                onCall = false;
                phase = "idle";
                speechQueue = [];
                speakSerial += 1;
                speaking = false;
                speechPlaying = false;
                stopMic();
                talk.setAttribute("aria-pressed", "false");
                talk.textContent = "Voice channel";
                if (window.speechSynthesis) window.speechSynthesis.cancel();
                if (voiceNote) voiceNote.textContent = "Voice channel closed.";
                return;
            }
            if (!selected) selectAgent(ceo, true);
            openVoiceChannel();
        });
        canvas.addEventListener("pointerdown", openVoiceChannel);
    } else if (talk) {
        talk.addEventListener("click", function () {
            if (voiceNote) {
                voiceNote.hidden = false;
                voiceNote.textContent = "This browser has no microphone recognition. Type the department and the CEO will speak.";
            }
            if (!greeted) {
                greeted = true;
                speak("How can I help you?");
            }
        });
    }

    if (fullscreenButton && floorWrap && floorWrap.requestFullscreen) {
        fullscreenButton.addEventListener("click", function () {
            if (document.fullscreenElement) document.exitFullscreen();
            else floorWrap.requestFullscreen();
        });
        document.addEventListener("fullscreenchange", function () {
            fullscreenButton.textContent = document.fullscreenElement ? "Exit full screen" : "Full screen";
            resize();
        });
    }

    form.addEventListener("submit", function (event) {
        event.preventDefault();
        var spoken = message.value.trim();
        if (!spoken) {
            if (!askingId && phase === "busy") {
                phase = onCall ? "listen" : "idle";
                armMic();
            }
            return;
        }
        message.value = "";
        cutSpeech();
        askSerial += 1;
        var mine = askSerial;
        var fromCeo = !selected || selected.ceo;
        var target = routeAgent(spoken);
        var voice = speakReply;
        speakReply = false;
        if (!target || !target.ask_url) {
            answer.hidden = false;
            answer.textContent = "CEO: Tell me the department or the person. DMV, PSB, finance, TLC, sales, marketing, or a carrier.";
            showWork(ceoPerson, "Which department?");
            speak("How can I help you?");
            return;
        }
        var handoff = fromCeo || (selected && selected.id !== target.id);
        selectAgent(target, true);
        if (handoff) {
            walkCeoToward(findPersonGroup(target.id));
            showWork(ceoPerson, "");
            showWork(findPersonGroup(target.id), "Yes boss!");
            answer.hidden = false;
            answer.textContent = "Yes boss!";
            message.value = "";
            var greetedId = target.id;
            speak("Yes boss!", function () {
                showWork(findPersonGroup(greetedId), "");
            });
            return;
        }
        showWork(findPersonGroup(target.id), "Working on it");
        var token = form.querySelector("[name=csrfmiddlewaretoken]").value;
        askingId = target.id;
        answer.hidden = false;
        answer.textContent = "Working on it";
        speak("Working on it");
        fetch(target.ask_url, {
            method: "POST",
            headers: {
                "X-CSRFToken": token,
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Offline-Replay": "1"
            },
            body: new URLSearchParams({ message: spoken }),
            cache: "no-store"
        }).then(function (response) {
            return response.json().then(function (body) {
                if (mine !== askSerial) return;
                var text = (body && (body.response || body.error)) || "The office did not answer.";
                answer.textContent = text;
                askingId = null;
                showWork(findPersonGroup(target.id), "");
                speak(spokenAnswer(text));
            });
        }).catch(function () {
            if (mine !== askSerial) return;
            answer.textContent = "The request did not reach the office.";
            askingId = null;
            showWork(findPersonGroup(target.id), "");
            showWork(ceoPerson, "");
            doneTalking();
        });
    });

    // ── Live 60fps Lifelike Animation Loop ─────────────────────────
    var lastTime = performance.now();
    function frame(now) {
        var dt = Math.min(0.05, Math.max(0.001, (now - lastTime) / 1000));
        lastTime = now;
        var t = now * 0.001;

        for (var i = 0; i < people.length; i++) {
            var person = people[i];
            var ud = person.userData;
            var isBusy = (askingId && ud.agent.id === askingId) || (relayWorkerId && ud.agent.id === relayWorkerId);
            var isSel = selected && ud.agent.id === selected.id;
            var isHov = hoveredPerson === person;

            // Selection / hover / busy floor ring halo
            if (isBusy) {
                ud.haloMat.color.setHex(0xf59e0b);
                ud.haloMat.opacity = 0.55 + 0.35 * Math.sin(t * 6.0);
                ud.torsoMat.emissive.setHex(0x613800);
            } else if (isSel) {
                ud.haloMat.color.setHex(0x4f46e5);
                ud.haloMat.opacity = 0.78;
                ud.torsoMat.emissive.setHex(0x161b4d);
            } else if (isHov) {
                ud.haloMat.color.setHex(0x0ea5e9);
                ud.haloMat.opacity = 0.55;
                ud.torsoMat.emissive.setHex(0x082a45);
            } else {
                ud.haloMat.opacity = 0.0;
                ud.torsoMat.emissive.setHex(0x000000);
            }

            // Natural chest breathing & attentive posture
            var breath = Math.sin(t * 1.6 + ud.animPhase);
            if (ud.standing) {
                ud.upperBody.rotation.x = 0.02 + breath * 0.012;
                ud.upperBody.position.y = 0.90 + breath * 0.004;
                if (ud.walkTo) {
                    var dx = ud.walkTo.x - person.position.x;
                    var dz = ud.walkTo.z - person.position.z;
                    var dist = Math.sqrt(dx * dx + dz * dz);
                    if (dist < 0.12) {
                        ud.walkTo = null;
                        ud.forearms[0].rotation.x = -0.18;
                        ud.forearms[1].rotation.x = -0.18;
                    } else {
                        var step = Math.min(dist, dt * 3.4);
                        person.position.x += (dx / dist) * step;
                        person.position.z += (dz / dist) * step;
                        person.rotation.y = Math.atan2(dx, dz);
                        var swing = Math.sin(t * 8) * 0.35;
                        ud.forearms[0].rotation.x = -0.18 + swing;
                        ud.forearms[1].rotation.x = -0.18 - swing;
                    }
                } else {
                    person.rotation.y = Math.sin(t * 0.35 + ud.animPhase) * 0.12;
                }
            } else {
                ud.upperBody.rotation.x = (isBusy ? 0.14 : 0.08) + breath * 0.015;
                ud.upperBody.position.y = 0.53 + breath * 0.003;
                var typeRate = isBusy ? ud.typeSpeed * 1.9 : ud.typeSpeed;
                ud.forearms[0].rotation.x = -1.46 + Math.sin(t * typeRate + ud.animPhase) * (isBusy ? 0.065 : 0.030);
                ud.forearms[1].rotation.x = -1.46 + Math.cos(t * typeRate * 0.92 + ud.animPhase) * (isBusy ? 0.055 : 0.024);
            }

            // Subtle human head glances (checking screen, glancing when selected)
            var lookWave = Math.sin(t * 0.55 + ud.animPhase * 2.0);
            ud.headGroup.rotation.y = (isSel ? 0.18 : 0.0) + lookWave * 0.10;
            ud.headGroup.rotation.x = (isBusy ? 0.10 : 0.04) + Math.sin(t * 1.2 + ud.animPhase) * 0.035;
        }

        moveHandoff(t);
        applyCamera(dt);
        renderer.render(scene, camera);
        requestAnimationFrame(frame);
    }

    var relayBanner = document.getElementById("office-relay");
    var relayTitle = document.getElementById("office-relay-title");
    var relayDetail = document.getElementById("office-relay-detail");
    var relayFloor = document.getElementById("office-floor");
    var relayNow = null;
    var handoffFrom = null;
    var handoffTo = null;
    var handoffBlend = 0;

    function stepAgentName(step) {
        var person = personByCode(step && step.code);
        if (person && person.userData.agent && person.userData.agent.name) return person.userData.agent.name;
        return (step && step.title) || "";
    }

    function personByCode(code) {
        if (!code) return null;
        for (var i = 0; i < people.length; i++) {
            if ((people[i].userData.agent.code || "") === code) return people[i];
        }
        return null;
    }

    function personForPortal(portal) {
        if (!portal) return null;
        var byCode = personByCode(portal.code);
        if (byCode) return byCode;
        var name = String(portal.name || "").toLowerCase();
        for (var i = 0; i < people.length; i++) {
            var agent = people[i].userData.agent;
            if (agent.carrier && name && String(agent.name || "").toLowerCase().indexOf(name) !== -1) return people[i];
        }
        return null;
    }

    function clearRelayMarks() {
        relayWorkerId = null;
        people.forEach(function (person) {
            person.userData.relayNote = "";
            if (!askingId || person.userData.agent.id !== askingId) showWork(person, "");
        });
    }

    function applyRelay(payload) {
        relayNow = payload && payload.active ? payload : null;
        if (!relayBanner) return;
        if (!relayNow) {
            relayBanner.hidden = true;
            handoffPacket.visible = false;
            clearRelayMarks();
            return;
        }
        relayBanner.hidden = false;
        relayBanner.classList.toggle("is-stopped", relayNow.status === "stopped");
        relayBanner.classList.toggle("is-done", relayNow.status === "briefed");
        var clientName = relayNow.client || "This quote";
        var beat = relayBeat();
        var who = beat && beat.person && beat.person.userData.agent.name
            ? beat.person.userData.agent.name
            : "";
        var chain = (relayNow.steps || []).map(stepAgentName);
        var portalPerson = personForPortal(relayNow.portal);
        var portalName = portalPerson && portalPerson.userData.agent.name
            ? portalPerson.userData.agent.name
            : ((relayNow.portal && relayNow.portal.name) || "");
        if (portalName) chain.push(portalName);
        if (relayNow.status === "stopped") relayTitle.textContent = (who || "An agent") + " stopped " + clientName;
        else if (relayNow.status === "briefed") relayTitle.textContent = (who || portalName || "The office") + " finished " + clientName;
        else relayTitle.textContent = (who || "The office") + " has " + clientName;
        var names = chain.filter(Boolean).join("  →  ");
        relayDetail.textContent = relayNow.brief ? names + ". " + relayNow.brief : names;
        if (relayNow.speak && relaySpokenId !== relayNow.id) {
            relaySpokenId = relayNow.id;
            speak(relayNow.brief || "The quote check is finished.");
            var heardUrl = relayFloor ? relayFloor.getAttribute("data-relay-heard") : "";
            var tokenNode = form ? form.querySelector("[name=csrfmiddlewaretoken]") : null;
            if (heardUrl && tokenNode) {
                fetch(heardUrl, {
                    method: "POST",
                    headers: {
                        "X-CSRFToken": tokenNode.value,
                        "Content-Type": "application/x-www-form-urlencoded",
                        "X-Offline-Replay": "1"
                    },
                    body: new URLSearchParams({ relay_id: String(relayNow.id) }),
                    cache: "no-store"
                }).catch(function () { /* the banner still shows the brief */ });
            }
        }
    }

    function relayBeat() {
        if (!relayNow) return null;
        var steps = relayNow.steps || [];
        var seconds = Number(relayNow.step_seconds) || 3.2;
        var elapsed = Math.max(0, (Date.now() - Number(relayNow.started_ms || Date.now())) / 1000);
        var failedAt = -1;
        for (var i = 0; i < steps.length; i++) {
            if (!steps[i].ok) { failedAt = i; break; }
        }
        if (relayNow.status === "stopped" && failedAt >= 0) {
            return { person: personByCode(steps[failedAt].code), note: "Stopped the file", from: failedAt > 0 ? personByCode(steps[failedAt - 1].code) : null, blend: 1 };
        }
        var index = Math.min(steps.length, Math.floor(elapsed / seconds));
        if (index < steps.length) {
            var local = (elapsed - index * seconds) / seconds;
            return {
                person: personByCode(steps[index].code),
                note: "Checking the file",
                from: index > 0 ? personByCode(steps[index - 1].code) : null,
                blend: local
            };
        }
        return {
            person: personForPortal(relayNow.portal),
            note: "On the portal",
            from: steps.length ? personByCode(steps[steps.length - 1].code) : null,
            blend: 1
        };
    }

    function moveHandoff(t) {
        var beat = relayBeat();
        if (!beat || !beat.person) {
            handoffPacket.visible = false;
            if (!beat) relayWorkerId = null;
            return;
        }
        relayWorkerId = beat.person.userData.agent.id;
        if (beat.person.userData.relayNote !== beat.note) {
            beat.person.userData.relayNote = beat.note;
            showWork(beat.person, beat.note);
        }
        people.forEach(function (person) {
            if (person === beat.person) return;
            if (askingId && person.userData.agent.id === askingId) return;
            if (person.userData.relayNote) {
                person.userData.relayNote = "";
                showWork(person, "");
            }
        });
        var target = beat.person.position;
        var origin = beat.from ? beat.from.position : target;
        var blend = Math.max(0, Math.min(1, beat.blend || 0));
        handoffPacket.visible = true;
        handoffPacket.position.set(
            origin.x + (target.x - origin.x) * blend,
            1.35 + Math.sin(t * 6) * 0.06,
            origin.z + (target.z - origin.z) * blend
        );
        handoffPacket.rotation.y = t * 1.4;
        if (beat.from && blend < 0.98) walkCeoToward(beat.person);
    }

    function pollRelay() {
        var url = relayFloor ? relayFloor.getAttribute("data-relay-url") : "";
        if (!url) return;
        fetch(url, { cache: "no-store", headers: { "X-Offline-Replay": "1" } })
            .then(function (response) { return response.json(); })
            .then(applyRelay)
            .catch(function () { /* the floor keeps the last handoff */ });
    }
    pollRelay();
    setInterval(pollRelay, 2000);

    selectAgent(ceo, false);

    resize();
    if (window.ResizeObserver) {
        new ResizeObserver(resize).observe(canvas.parentElement || canvas);
    }
    window.addEventListener("resize", resize);
    requestAnimationFrame(frame);
})();
