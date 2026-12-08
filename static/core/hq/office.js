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
        renderer = new THREE.WebGLRenderer({ canvas: canvas, antialias: true });
    } catch (error) {
        document.getElementById("office-fallback").hidden = false;
        return;
    }
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setClearColor(0xf3f4f6, 1);
    renderer.shadowMap.enabled = true;
    if (THREE.PCFSoftShadowMap) renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    if (THREE.SRGBColorSpace) renderer.outputColorSpace = THREE.SRGBColorSpace;
    if (THREE.ACESFilmicToneMapping) {
        renderer.toneMapping = THREE.ACESFilmicToneMapping;
        renderer.toneMappingExposure = 1.08;
    }

    var scene = new THREE.Scene();
    var camera = new THREE.PerspectiveCamera(32, 1, 0.1, 240);
    var target = new THREE.Vector3(0, 0, 0);
    var orbit = { yaw: 0.78, pitch: 1.0, distance: 58 };
    var people = [];
    var selected = null;
    var askingId = null;
    var GROUND = 0.12;

    scene.add(new THREE.HemisphereLight(0xf7fbff, 0xd7c4a8, 1.25));
    var sun = new THREE.DirectionalLight(0xfff6ea, 1.55);
    sun.position.set(-18, 28, 10);
    sun.castShadow = true;
    sun.shadow.mapSize.set(2048, 2048);
    sun.shadow.camera.left = -28;
    sun.shadow.camera.right = 28;
    sun.shadow.camera.top = 24;
    sun.shadow.camera.bottom = -24;
    scene.add(sun);
    var fill = new THREE.DirectionalLight(0xdbeafe, 0.45);
    fill.position.set(16, 12, 14);
    scene.add(fill);

    function mat(color, rough, extra) {
        var options = { color: color, roughness: rough === undefined ? 0.6 : rough };
        if (extra) Object.keys(extra).forEach(function (key) { options[key] = extra[key]; });
        return new THREE.MeshStandardMaterial(options);
    }

    function add(geometry, material, x, y, z) {
        var mesh = new THREE.Mesh(geometry, material);
        mesh.position.set(x, y, z);
        mesh.castShadow = true;
        mesh.receiveShadow = true;
        scene.add(mesh);
        return mesh;
    }

    function woodTexture() {
        var canvasTex = document.createElement("canvas");
        canvasTex.width = 256;
        canvasTex.height = 512;
        var ctx = canvasTex.getContext("2d");
        ctx.fillStyle = "#e7c89a";
        ctx.fillRect(0, 0, 256, 512);
        for (var i = 0; i < 8; i++) {
            ctx.fillStyle = i % 2 ? "#e4c39a" : "#f1d7b2";
            ctx.fillRect(0, i * 64, 256, 62);
            ctx.strokeStyle = "rgba(120, 78, 36, 0.28)";
            ctx.beginPath();
            ctx.moveTo(0, i * 64);
            ctx.lineTo(256, i * 64);
            ctx.stroke();
            ctx.strokeStyle = "rgba(255,255,255,0.18)";
            ctx.beginPath();
            ctx.moveTo(40 + (i * 37) % 160, i * 64 + 8);
            ctx.bezierCurveTo(80, i * 64 + 20, 120, i * 64 + 40, 220, i * 64 + 18);
            ctx.stroke();
        }
        var texture = new THREE.CanvasTexture(canvasTex);
        texture.wrapS = THREE.RepeatWrapping;
        texture.wrapT = THREE.RepeatWrapping;
        texture.repeat.set(4, 18);
        if (THREE.SRGBColorSpace) texture.colorSpace = THREE.SRGBColorSpace;
        return texture;
    }

    var oak = mat(0xffffff, 0.55);
    oak.map = woodTexture();
    var black = mat(0x1c1f24, 0.35, { metalness: 0.45 });
    var white = mat(0xf7f5f2, 0.82);
    var glassMat = mat(0xd7e7f4, 0.05, { transparent: true, opacity: 0.16, metalness: 0.05 });
    var rugMat = mat(0xd5d8de, 0.92);
    var pantsMat = mat(0x2c3440, 0.7);
    var skinTones = [0xf3c7a6, 0xe0ac7a, 0xc68642, 0x8d5524, 0xf6d7c2].map(function (color) {
        return mat(color, 0.55);
    });
    var hairTones = [0x241c16, 0x4a3424, 0x111111, 0x6a4328].map(function (color) {
        return mat(color, 0.65);
    });
    var shirtHex = [0xf8fafc, 0x1e3a8a, 0x334155, 0xe2e8f0, 0x0f766e, 0x9a3412, 0xf1f5f9];
    var torsoGeo = new THREE.CapsuleGeometry(0.11, 0.26, 4, 8);
    var headGeo = new THREE.SphereGeometry(0.105, 14, 12);
    var hairGeo = new THREE.SphereGeometry(0.112, 12, 10);
    var limbGeo = new THREE.CapsuleGeometry(0.04, 0.2, 3, 6);
    var postGeo = new THREE.BoxGeometry(0.08, 2.55, 0.08);

    add(new THREE.BoxGeometry(46, 1.25, 34), mat(0x2a2f36, 0.92), 0, -0.64, 0);
    var floor = add(new THREE.BoxGeometry(40, 0.16, 28), oak, 0, 0.04, 0);
    floor.castShadow = false;

    add(new THREE.BoxGeometry(40.2, 2.7, 0.16), white, 0, 1.45, -13.95);
    add(new THREE.BoxGeometry(0.16, 2.7, 28), white, 19.95, 1.45, 0);

    var city = document.createElement("canvas");
    city.width = 128;
    city.height = 320;
    var cityCtx = city.getContext("2d");
    var sky = cityCtx.createLinearGradient(0, 0, 0, 320);
    sky.addColorStop(0, "#d5e4f2");
    sky.addColorStop(1, "#8eacC8");
    cityCtx.fillStyle = sky;
    cityCtx.fillRect(0, 0, 128, 320);
    for (var tower = 0; tower < 10; tower++) {
        var height = 70 + ((tower * 53) % 160);
        cityCtx.fillStyle = tower % 2 ? "#7f96ab" : "#9eb2c4";
        cityCtx.fillRect(6 + tower * 12, 320 - height, 9, height);
    }
    var cityTex = new THREE.CanvasTexture(city);
    var cityPlane = add(new THREE.PlaneGeometry(28, 8), mat(0xffffff, 1, { map: cityTex }), -21.2, 2.4, 0);
    cityPlane.rotation.y = Math.PI / 2;
    cityPlane.castShadow = false;

    var paneGeo = new THREE.BoxGeometry(1.55, 2.15, 0.04);
    for (var pane = 0; pane < 16; pane++) {
        add(paneGeo, glassMat, -19.85, 1.45, -12.2 + pane * 1.62);
        add(new THREE.BoxGeometry(0.06, 2.55, 0.06), black, -19.85, 1.35, -13 + pane * 1.62);
    }
    add(new THREE.BoxGeometry(0.2, 0.08, 26), black, -19.7, 2.55, 0);
    for (var slat = 0; slat < 14; slat++) {
        add(new THREE.BoxGeometry(3.2, 0.06, 0.14), mat(0xc4a574, 0.55), -17.2, 2.62, -12 + slat * 1.7);
    }

    function glassRoom(x, z, w, d) {
        add(new THREE.BoxGeometry(w - 0.2, 0.02, d - 0.2), rugMat, x, GROUND + 0.01, z).castShadow = false;
        [[-w / 2, -d / 2], [w / 2, -d / 2], [-w / 2, d / 2], [w / 2, d / 2]].forEach(function (corner) {
            add(postGeo, black, x + corner[0], 1.35, z + corner[1]);
        });
        add(new THREE.BoxGeometry(w, 0.06, 0.06), black, x, 2.58, z - d / 2);
        add(new THREE.BoxGeometry(w, 0.06, 0.06), black, x, 2.58, z + d / 2);
        add(new THREE.BoxGeometry(0.06, 0.06, d), black, x - w / 2, 2.58, z);
        add(new THREE.BoxGeometry(0.06, 0.06, d), black, x + w / 2, 2.58, z);
        add(new THREE.BoxGeometry(w, 2.4, 0.1), white, x, 1.28, z - d / 2);
        var walls = [
            [w, 2.2, 0.03, 0, d / 2],
            [0.03, 2.2, d, -w / 2, 0],
            [0.03, 2.2, d, w / 2, 0]
        ];
        walls.forEach(function (wall) {
            var paneMesh = add(new THREE.BoxGeometry(wall[0], wall[1], wall[2]), glassMat, x + wall[3], 1.3, z + wall[4]);
            paneMesh.castShadow = false;
        });
    }

    glassRoom(-13, -10, 7.2, 5.2);
    glassRoom(-5, -10, 7.2, 5.2);
    glassRoom(3, -10, 7.2, 5.2);
    glassRoom(11, -10, 7.2, 5.2);
    glassRoom(15, -3.5, 6.4, 8.4);
    glassRoom(10.5, 8.6, 12.5, 7.4);

    function plant(x, z, scale) {
        add(new THREE.CylinderGeometry(0.18 * scale, 0.22 * scale, 0.32 * scale, 8), mat(0xd7ddd4, 0.8), x, GROUND + 0.16 * scale, z);
        var leaves = add(new THREE.SphereGeometry(0.38 * scale, 10, 8), mat(0x2f7d45, 0.72), x, GROUND + 0.62 * scale, z);
        leaves.scale.y = 0.85;
    }

    [[-16.2, -6], [-16.2, 1.5], [6.2, -1], [4.2, 5.5], [16.5, 10], [-6, 6.5], [8, -6]].forEach(function (spot, index) {
        plant(spot[0], spot[1], index % 2 ? 1.15 : 0.85);
    });

    var cabinetColors = [0xf97316, 0xf5c542, 0x14b8a6, 0xfb7185];
    cabinetColors.forEach(function (color, index) {
        add(new THREE.BoxGeometry(1.15, 0.9, 0.55), mat(color, 0.45), -16.6 + index * 1.2, GROUND + 0.48, 11.3);
    });
    add(new THREE.BoxGeometry(5.1, 0.08, 0.62), white, -14.8, GROUND + 0.96, 11.3);
    add(new THREE.BoxGeometry(0.7, 1.5, 0.6), mat(0x334155, 0.4, { metalness: 0.3 }), -17.6, GROUND + 0.75, 10.2);
    add(new THREE.BoxGeometry(1.5, 0.85, 0.7), mat(0x14b8a6, 0.4), -13.2, GROUND + 0.42, 9.2);
    add(new THREE.BoxGeometry(1.6, 0.06, 0.8), white, -13.2, GROUND + 0.88, 9.2);
    [-0.55, 0, 0.55].forEach(function (offset) {
        add(new THREE.CylinderGeometry(0.12, 0.12, 0.55, 8), black, -13.2 + offset, GROUND + 0.28, 8.5);
    });
    add(new THREE.SphereGeometry(0.12, 10, 8), mat(0xf8fafc, 0.3), -13.2, 2.15, 9.2);

    add(new THREE.BoxGeometry(4.8, 0.03, 3.4), mat(0xc5ccd6, 0.9), 3.4, GROUND + 0.02, 1.6);
    add(new THREE.BoxGeometry(1.8, 0.42, 0.7), mat(0x9aa3b2, 0.75), 2.6, GROUND + 0.32, 2.3);
    add(new THREE.BoxGeometry(1.1, 0.4, 0.7), mat(0xd8dee8, 0.75), 4.5, GROUND + 0.3, 1.1);
    add(new THREE.CylinderGeometry(0.42, 0.42, 0.08, 16), mat(0xf8fafc, 0.4), 3.5, GROUND + 0.28, 1.5);

    add(new THREE.BoxGeometry(6.4, 0.08, 1.15), oak, 10.5, GROUND + 0.74, 8.6);
    for (var seat = 0; seat < 8; seat++) {
        var side = seat < 4 ? -0.85 : 0.85;
        var along = -2.1 + (seat % 4) * 1.4;
        add(new THREE.BoxGeometry(0.42, 0.08, 0.42), black, 10.5 + along, GROUND + 0.46, 8.6 + side);
        add(new THREE.BoxGeometry(0.42, 0.4, 0.06), black, 10.5 + along, GROUND + 0.7, 8.6 + side + (side > 0 ? 0.18 : -0.18));
    }
    add(new THREE.BoxGeometry(2.2, 1.15, 0.06), mat(0xe8eef5, 0.4), 16.2, GROUND + 1.35, 4.2);

    add(new THREE.BoxGeometry(1.8, 0.95, 0.55), mat(0xf3efe6, 0.5), -16.8, GROUND + 0.5, 3.1);
    add(new THREE.BoxGeometry(0.08, 1.3, 1.1), white, -18.4, GROUND + 1.3, 3.1);

    var deskTop = new THREE.BoxGeometry(0.92, 0.06, 0.52);
    var monitorGeo = new THREE.BoxGeometry(0.36, 0.24, 0.03);
    var screenMat = mat(0x38bdf8, 0.25, { emissive: 0x0369a1, emissiveIntensity: 0.45 });

    function deskAt(x, z) {
        add(deskTop, oak, x, GROUND + 0.74, z);
        add(new THREE.BoxGeometry(0.05, 0.7, 0.05), black, x - 0.36, GROUND + 0.38, z - 0.16);
        add(new THREE.BoxGeometry(0.05, 0.7, 0.05), black, x + 0.36, GROUND + 0.38, z - 0.16);
        add(monitorGeo, black, x, GROUND + 1.02, z - 0.16);
        var screen = add(new THREE.BoxGeometry(0.3, 0.18, 0.01), screenMat, x, GROUND + 1.02, z - 0.14);
        screen.castShadow = false;
    }

    function seatPerson(x, z, agent, index) {
        deskAt(x, z - 0.42);
        var group = new THREE.Group();
        group.position.set(x, GROUND, z);
        group.rotation.y = Math.PI;
        var shirt = mat(shirtHex[index % shirtHex.length], 0.5);
        var torso = new THREE.Mesh(torsoGeo, shirt);
        torso.position.y = 0.78;
        torso.castShadow = true;
        group.add(torso);
        var head = new THREE.Mesh(headGeo, skinTones[index % skinTones.length]);
        head.position.y = 1.08;
        head.castShadow = true;
        group.add(head);
        var hair = new THREE.Mesh(hairGeo, hairTones[index % hairTones.length]);
        hair.position.set(0, 1.15, -0.02);
        hair.scale.set(1.02, 0.5, 1.02);
        group.add(hair);
        [-0.07, 0.07].forEach(function (offset) {
            var thigh = new THREE.Mesh(limbGeo, pantsMat);
            thigh.position.set(offset, 0.5, 0.14);
            thigh.rotation.x = Math.PI / 2;
            group.add(thigh);
            var shin = new THREE.Mesh(limbGeo, pantsMat);
            shin.position.set(offset, 0.28, 0.28);
            group.add(shin);
            var arm = new THREE.Mesh(limbGeo, shirt);
            arm.position.set(offset * 2.4, 0.78, 0.02);
            arm.rotation.z = offset > 0 ? -0.4 : 0.4;
            group.add(arm);
        });
        add(new THREE.BoxGeometry(0.36, 0.06, 0.36), black, x, GROUND + 0.46, z);
        group.userData.agent = agent;
        group.userData.body = torso;
        group.userData.base = shirt.color.getHex();
        scene.add(group);
        people.push(group);
    }

    pods.forEach(function (pod) {
        var label = document.createElement("canvas");
        label.width = 256;
        label.height = 64;
        var ctx = label.getContext("2d");
        ctx.fillStyle = "rgba(255,255,255,0.94)";
        ctx.fillRect(8, 10, 240, 44);
        ctx.fillStyle = "#142033";
        ctx.font = "700 26px sans-serif";
        ctx.fillText(pod.code + "  " + pod.name.slice(0, 16), 18, 40);
        var sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(label), transparent: true }));
        sprite.position.set(pod.x, 2.85, pod.z);
        sprite.scale.set(2.4, 0.6, 1);
        scene.add(sprite);
        pod.agents.forEach(function (agent, index) {
            var column = index % 3;
            var row = Math.floor(index / 3);
            seatPerson(pod.x - 0.95 + column * 0.95, pod.z + row * 1.05, agent, index + pod.code.charCodeAt(0));
        });
    });

    function resize() {
        var width = canvas.clientWidth || canvas.parentElement.clientWidth;
        var height = canvas.clientHeight || 780;
        renderer.setSize(width, height, false);
        camera.aspect = width / height;
        camera.updateProjectionMatrix();
    }

    function placeCamera() {
        orbit.pitch = Math.max(0.4, Math.min(1.25, orbit.pitch));
        orbit.distance = Math.max(18, Math.min(78, orbit.distance));
        camera.position.set(
            target.x + Math.sin(orbit.yaw) * Math.cos(orbit.pitch) * orbit.distance,
            target.y + Math.sin(orbit.pitch) * orbit.distance,
            target.z + Math.cos(orbit.yaw) * Math.cos(orbit.pitch) * orbit.distance
        );
        camera.lookAt(target);
    }

    var dragging = false;
    var moved = false;
    var lastX = 0;
    var lastY = 0;
    canvas.addEventListener("pointerdown", function (event) {
        dragging = true;
        moved = false;
        lastX = event.clientX;
        lastY = event.clientY;
        canvas.setPointerCapture(event.pointerId);
    });
    canvas.addEventListener("pointerup", function () { dragging = false; });
    canvas.addEventListener("pointermove", function (event) {
        if (!dragging) return;
        if (Math.abs(event.clientX - lastX) + Math.abs(event.clientY - lastY) > 4) moved = true;
        orbit.yaw -= (event.clientX - lastX) * 0.006;
        orbit.pitch += (event.clientY - lastY) * 0.004;
        lastX = event.clientX;
        lastY = event.clientY;
    });
    canvas.addEventListener("wheel", function (event) {
        event.preventDefault();
        orbit.distance += event.deltaY * 0.02;
    }, { passive: false });

    var raycaster = new THREE.Raycaster();
    var pointer = new THREE.Vector2();
    var nameNode = document.getElementById("office-agent-name");
    var roleNode = document.getElementById("office-agent-role");
    var form = document.getElementById("office-ask");
    var answer = document.getElementById("office-answer");
    var message = document.getElementById("office-message");
    var talk = document.getElementById("office-talk");
    var voiceNote = document.getElementById("office-voice");
    var floorWrap = document.getElementById("office-floor");
    var fullscreenButton = document.getElementById("office-fullscreen");
    var onCall = false;
    var speakReply = false;
    var recognition = null;

    function selectAgent(agent) {
        selected = agent;
        nameNode.textContent = agent.name;
        roleNode.textContent = agent.role + " — " + agent.responsibility;
        form.hidden = false;
        answer.hidden = true;
        if (onCall && voiceNote) {
            voiceNote.hidden = false;
            voiceNote.textContent = "On a call with " + agent.name + ". Speak when you're ready.";
        }
    }

    function agentFrom(object) {
        var node = object;
        while (node) {
            if (node.userData && node.userData.agent) return node;
            node = node.parent;
        }
        return null;
    }

    canvas.addEventListener("click", function (event) {
        var rect = canvas.getBoundingClientRect();
        pointer.x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
        pointer.y = -((event.clientY - rect.top) / rect.height) * 2 + 1;
        raycaster.setFromCamera(pointer, camera);
        var hits = raycaster.intersectObjects(people, true);
        if (moved || !hits.length) return;
        var group = agentFrom(hits[0].object);
        if (group) selectAgent(group.userData.agent);
    });

    document.querySelectorAll("[data-pick]").forEach(function (button) {
        button.addEventListener("click", function () {
            var id = Number(button.getAttribute("data-pick"));
            pods.forEach(function (pod) {
                pod.agents.forEach(function (agent) {
                    if (agent.id === id) selectAgent(agent);
                });
            });
        });
    });

    function speak(text, then) {
        if (!window.speechSynthesis) {
            if (then) then();
            return;
        }
        window.speechSynthesis.cancel();
        var utter = new SpeechSynthesisUtterance(String(text || "").replace(/\s+/g, " ").slice(0, 550));
        utter.lang = navigator.language || "en-US";
        utter.rate = 1;
        utter.onend = function () { if (then) then(); };
        window.speechSynthesis.speak(utter);
    }

    function listenAgain() {
        if (!onCall || !recognition) return;
        try { recognition.start(); } catch (error) { /* already listening */ }
    }

    if (talk && (window.SpeechRecognition || window.webkitSpeechRecognition)) {
        var SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
        recognition = new SpeechRecognition();
        recognition.lang = navigator.language || "en-US";
        recognition.interimResults = false;
        recognition.onresult = function (event) {
            var said = event.results[0][0].transcript;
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
                talk.textContent = "Call by voice";
                talk.setAttribute("aria-pressed", "false");
                voiceNote.textContent = "The browser blocked the microphone. Allow it, or type the request.";
            } else if (event.error !== "no-speech" && event.error !== "aborted") {
                voiceNote.textContent = "The microphone did not catch that. Try again, or type it.";
            }
        };
        recognition.onend = function () {
            if (onCall && !askingId && !speakReply) listenAgain();
        };
        talk.addEventListener("click", function () {
            if (!selected) {
                if (voiceNote) {
                    voiceNote.hidden = false;
                    voiceNote.textContent = "Click a person first, then call them.";
                }
                return;
            }
            onCall = !onCall;
            talk.setAttribute("aria-pressed", onCall ? "true" : "false");
            talk.textContent = onCall ? "End call" : "Call by voice";
            if (!onCall) {
                try { recognition.stop(); } catch (error) { /* already stopped */ }
                if (window.speechSynthesis) window.speechSynthesis.cancel();
                if (voiceNote) voiceNote.textContent = "Call ended.";
                return;
            }
            if (voiceNote) {
                voiceNote.hidden = false;
                voiceNote.textContent = "On a call with " + selected.name + ". Speak when you're ready.";
            }
            listenAgain();
        });
    } else if (talk) {
        talk.addEventListener("click", function () {
            if (voiceNote) {
                voiceNote.hidden = false;
                voiceNote.textContent = "This browser has no speech recognition. Type the request instead.";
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
        if (!selected || !message.value.trim()) return;
        var token = form.querySelector("[name=csrfmiddlewaretoken]").value;
        var voice = speakReply;
        speakReply = false;
        askingId = selected.id;
        answer.hidden = false;
        answer.textContent = "Working from the records…";
        if (voice) speak("I'm " + selected.name + ". I'm looking at the records now.");
        fetch(selected.ask_url, {
            method: "POST",
            headers: { "X-CSRFToken": token, "Content-Type": "application/x-www-form-urlencoded" },
            body: new URLSearchParams({ message: message.value.trim() })
        }).then(function (response) {
            return response.json().then(function (body) {
                var text = body.response || body.error || "No answer was saved.";
                answer.textContent = text;
                askingId = null;
                if (voice) speak(text, listenAgain);
                else listenAgain();
            });
        }).catch(function () {
            answer.textContent = "The request did not reach the office.";
            askingId = null;
            listenAgain();
        });
    });

    function frame() {
        people.forEach(function (person) {
            var busy = askingId && person.userData.agent.id === askingId;
            person.userData.body.material.color.setHex(busy ? 0xf59e0b : person.userData.base);
            person.userData.body.material.emissive.setHex(busy ? 0x7c4a00 : 0x000000);
        });
        placeCamera();
        renderer.render(scene, camera);
        requestAnimationFrame(frame);
    }
    resize();
    window.addEventListener("resize", resize);
    frame();
})();
