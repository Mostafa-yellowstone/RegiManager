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
    renderer.setClearColor(0x8ec8f0, 1);
    renderer.shadowMap.enabled = true;

    var scene = new THREE.Scene();
    scene.fog = new THREE.Fog(0x8ec8f0, 38, 78);
    var camera = new THREE.PerspectiveCamera(42, 1, 0.1, 200);
    var target = new THREE.Vector3(0, 0.4, 3);
    var orbit = { yaw: 0.62, pitch: 0.72, distance: 24 };
    var people = [];
    var selected = null;
    var askingId = null;

    scene.add(new THREE.HemisphereLight(0xf4f8ff, 0xc5b497, 1.15));
    var sun = new THREE.DirectionalLight(0xfff4e0, 1.35);
    sun.position.set(12, 22, 8);
    sun.castShadow = true;
    sun.shadow.mapSize.set(1024, 1024);
    sun.shadow.camera.left = -24;
    sun.shadow.camera.right = 24;
    sun.shadow.camera.top = 22;
    sun.shadow.camera.bottom = -22;
    scene.add(sun);

    var floor = new THREE.Mesh(
        new THREE.BoxGeometry(36, 0.35, 28),
        new THREE.MeshStandardMaterial({ color: 0xf3efe6, roughness: 0.82 })
    );
    floor.position.set(0, -0.18, 4);
    floor.receiveShadow = true;
    scene.add(floor);

    function box(w, h, d, color, x, y, z, rough) {
        var mesh = new THREE.Mesh(
            new THREE.BoxGeometry(w, h, d),
            new THREE.MeshStandardMaterial({ color: color, roughness: rough === undefined ? 0.6 : rough })
        );
        mesh.position.set(x, y, z);
        mesh.castShadow = true;
        mesh.receiveShadow = true;
        scene.add(mesh);
        return mesh;
    }

    box(36.2, 1.35, 0.16, 0xfbfaf7, 0, 0.67, -9.9, 0.9);
    box(0.16, 1.35, 28, 0xfbfaf7, -17.9, 0.67, 4, 0.9);
    box(0.16, 1.35, 28, 0xfbfaf7, 17.9, 0.67, 4, 0.9);
    var glass = box(7.2, 1.7, 4.4, 0xd5eaf6, -11.2, 0.85, -6.2, 0.06);
    glass.material.transparent = true;
    glass.material.opacity = 0.42;
    box(2.6, 0.08, 1.15, 0xe7d7bc, -11.2, 0.72, -6.2, 0.45);
    box(4.6, 0.9, 0.7, 0xf7f4ee, 14.6, 0.45, -7.4, 0.4);
    box(4.6, 0.55, 0.45, 0x8fd0c6, 14.6, 1.05, -7.7, 0.35);
    [-1.5, 0, 1.5].forEach(function (offset) {
        box(0.34, 0.62, 0.34, 0x243140, 14.6 + offset, 0.31, -6.2, 0.45);
    });
    box(2.2, 0.42, 0.9, 0xb7c4d4, 0, 0.28, 15.2, 0.72);
    [[-15.4, -2], [15.2, 8], [0.2, 14.2], [-11, 12]].forEach(function (spot) {
        box(0.55, 0.38, 0.55, 0xd9ddd6, spot[0], 0.19, spot[1], 0.8);
        var plant = new THREE.Mesh(
            new THREE.SphereGeometry(0.42, 10, 10),
            new THREE.MeshStandardMaterial({ color: 0x2f8a4e, roughness: 0.75 })
        );
        plant.position.set(spot[0], 0.7, spot[1]);
        plant.castShadow = true;
        scene.add(plant);
    });

    var wood = new THREE.MeshStandardMaterial({ color: 0xe6d3b3, roughness: 0.55 });
    var leg = new THREE.MeshStandardMaterial({ color: 0x4d5966, roughness: 0.45 });
    var shirtColors = [0x2457c5, 0x0f6e56, 0xb45309, 0x7c3aed, 0x0f766e];

    pods.forEach(function (pod) {
        var label = document.createElement("canvas");
        label.width = 256;
        label.height = 64;
        var ctx = label.getContext("2d");
        ctx.fillStyle = "rgba(255,255,255,0.92)";
        ctx.fillRect(0, 8, 256, 48);
        ctx.fillStyle = "#142033";
        ctx.font = "700 28px sans-serif";
        ctx.fillText(pod.code + "  " + pod.name.slice(0, 16), 12, 42);
        var sprite = new THREE.Sprite(
            new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(label), transparent: true })
        );
        sprite.position.set(pod.x, 2.5, pod.z - 1.2);
        sprite.scale.set(3.2, 0.8, 1);
        scene.add(sprite);

        pod.agents.forEach(function (agent, index) {
            var column = index % 3;
            var row = Math.floor(index / 3);
            var x = pod.x - 1.1 + column * 1.15;
            var z = pod.z + row * 1.35;
            box(1.7, 0.02, 1.55, 0xd7e2ea, x, 0.02, z + 0.15, 0.95);
            var desk = new THREE.Mesh(new THREE.BoxGeometry(1.05, 0.07, 0.58), wood);
            desk.position.set(x, 0.74, z);
            desk.castShadow = true;
            scene.add(desk);
            box(0.06, 0.7, 0.06, 0x4d5966, x - 0.42, 0.35, z - 0.2, 0.5);
            box(0.06, 0.7, 0.06, 0x4d5966, x + 0.42, 0.35, z - 0.2, 0.5);
            var monitor = new THREE.Mesh(new THREE.BoxGeometry(0.42, 0.28, 0.04), leg);
            monitor.position.set(x, 1.04, z - 0.18);
            scene.add(monitor);
            var person = new THREE.Group();
            var body = new THREE.Mesh(
                new THREE.CapsuleGeometry(0.16, 0.28, 4, 8),
                new THREE.MeshStandardMaterial({ color: shirtColors[index % shirtColors.length], roughness: 0.45 })
            );
            body.position.y = 0.42;
            var head = new THREE.Mesh(
                new THREE.SphereGeometry(0.13, 12, 12),
                new THREE.MeshStandardMaterial({ color: 0xf0c7a8, roughness: 0.6 })
            );
            head.position.y = 0.78;
            person.add(body);
            person.add(head);
            person.position.set(x, 0.72, z + 0.42);
            person.userData.agent = agent;
            person.userData.body = body;
            person.userData.base = body.material.color.getHex();
            scene.add(person);
            people.push(person);
        });
    });

    function resize() {
        var width = canvas.clientWidth || canvas.parentElement.clientWidth;
        var height = canvas.clientHeight || 560;
        renderer.setSize(width, height, false);
        camera.aspect = width / height;
        camera.updateProjectionMatrix();
    }

    function placeCamera() {
        var pitch = Math.max(0.35, Math.min(1.25, orbit.pitch));
        orbit.pitch = pitch;
        orbit.distance = Math.max(16, Math.min(52, orbit.distance));
        camera.position.set(
            target.x + Math.sin(orbit.yaw) * Math.cos(pitch) * orbit.distance,
            target.y + Math.sin(pitch) * orbit.distance,
            target.z + Math.cos(orbit.yaw) * Math.cos(pitch) * orbit.distance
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
        orbit.yaw -= (event.clientX - lastX) * 0.008;
        orbit.pitch += (event.clientY - lastY) * 0.005;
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

    function selectAgent(agent) {
        selected = agent;
        nameNode.textContent = agent.name;
        roleNode.textContent = agent.role + " — " + agent.responsibility;
        form.hidden = false;
        answer.hidden = true;
    }

    canvas.addEventListener("click", function (event) {
        if (dragging) return;
        var rect = canvas.getBoundingClientRect();
        pointer.x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
        pointer.y = -((event.clientY - rect.top) / rect.height) * 2 + 1;
        raycaster.setFromCamera(pointer, camera);
        var hits = raycaster.intersectObjects(people, true);
        if (moved || !hits.length) return;
        var group = hits[0].object.parent;
        if (group && group.userData.agent) selectAgent(group.userData.agent);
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

    form.addEventListener("submit", function (event) {
        event.preventDefault();
        if (!selected || !message.value.trim()) return;
        var token = form.querySelector("[name=csrfmiddlewaretoken]").value;
        askingId = selected.id;
        answer.hidden = false;
        answer.textContent = "Working from the records…";
        fetch(selected.ask_url, {
            method: "POST",
            headers: { "X-CSRFToken": token },
            body: new URLSearchParams({ message: message.value.trim() })
        }).then(function (response) {
            return response.json().then(function (body) {
                answer.textContent = body.response || body.error || "No answer was saved.";
                askingId = null;
            });
        }).catch(function () {
            answer.textContent = "The request did not reach the office.";
            askingId = null;
        });
    });

    function frame() {
        people.forEach(function (person) {
            var busy = askingId && person.userData.agent.id === askingId;
            person.userData.body.material.color.setHex(busy ? 0xf59e0b : person.userData.base);
            person.userData.body.material.emissive = person.userData.body.material.emissive || new THREE.Color();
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
