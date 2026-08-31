import cv2
import mediapipe as mp
import csv
import os

# Init MediaPipe
mp_hands = mp.solutions.hands
hands = mp_hands.Hands(
    static_image_mode=False,
    max_num_hands=1,
    min_detection_confidence=0.5,
    min_tracking_confidence=0.5
)
mp_draw = mp.solutions.drawing_utils

CSV_FILE = 'gestures.csv'

# Start camera
cap = cv2.VideoCapture(0)
if not cap.isOpened():
    print("❌ Could not open webcam.")
    exit(1)

label = input("Enter gesture label (e.g., OK, Hello): ").strip()
if not label:
    print("❌ Label cannot be empty.")
    exit(1)

print(f"🎥 Collecting data for gesture: '{label}'")
print("Press 'c' to capture current hand frame. Press 'q' to quit.")

captured_count = 0

while True:
    success, frame = cap.read()
    if not success:
        print("❌ Failed to grab frame.")
        break

    frame = cv2.flip(frame, 1)
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    result = hands.process(rgb)

    landmarks = []
    if result.multi_hand_landmarks:
        hand_landmarks = result.multi_hand_landmarks[0]
        mp_draw.draw_landmarks(frame, hand_landmarks, mp_hands.HAND_CONNECTIONS)

        for lm in hand_landmarks.landmark:
            landmarks.append(lm.x)
            landmarks.append(lm.y)

    cv2.putText(frame, f'Gesture: {label} ({captured_count} saved)', (10, 30),
                cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 0), 2)
    cv2.putText(frame, "Press 'c' to capture | 'q' to quit", (10, frame.shape[0] - 10),
                cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1)

    cv2.imshow("SILEXA - Data Collection", frame)
    key = cv2.waitKey(1) & 0xFF

    if key == ord('c'):
        if len(landmarks) == 42:
            with open(CSV_FILE, 'a', newline='') as f:
                writer = csv.writer(f)
                writer.writerow(landmarks + [label])
            captured_count += 1
            print(f"✅ Captured sample {captured_count} for '{label}'")
        else:
            print("⚠️ No hand detected in current frame!")
    elif key == ord('q') or key == 27:
        break

cap.release()
cv2.destroyAllWindows()
print(f"🎉 Session complete. Total samples collected for '{label}': {captured_count}")
