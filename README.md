# SILEXA - Sign Language Detection Web Application

A modern web-based sign language detection system powered by AI and computer vision.

## Features

🎥 **Real-time Detection**: Instantly recognize sign language gestures using your webcam  
🧠 **AI-Powered**: Advanced machine learning algorithms for reliable recognition  
🗣️ **Voice to Sign**: Speech recognition converts spoken words into sign language visuals  
🔤 **Letter to Sign**: Interactive ASL alphabet guide and text-to-sign generator  
📊 **Data Collection**: Easy interface to collect and label new gesture data  
🔄 **Model Training**: Retrain the model with new data directly from the web interface  
🌐 **Web-Based**: Accessible in any modern browser  
📱 **Responsive**: Works on desktop, tablet, and mobile devices  

## Supported Gestures

- Letters: A, B, C, D, E, F, G, H, I, K, L, M, N, R, S, U, V, W, X
- Greetings: Hi, Hello, Good Morning, Good Afternoon
- Responses: No, OK, Thumbs Up, Surprised, Thinking, Nice!

## Quick Start

### 1. Installation

```bash
pip install -r requirements.txt
```

### 2. Run Application

```bash
python app.py
```

Open your browser to `http://localhost:5000`

### 3. Data Collection & Training (Optional)

```bash
# 1. Collect custom gesture data via webcam
python collect_data.py

# 2. Train / update model
python train_model.py

# 3. Launch Web App
python app.py
```

## Application Routes

- `/` - **Home Page**: System overview & features
- `/detect` - **Real-time Detection**: Webcam feed & ML recognition
- `/voice-to-sign` - **Voice to Sign**: Microphone speech to sign converter
- `/letter-to-sign` - **Letter to Sign**: Interactive ASL text & alphabet guide
- `/collect` - **Data Collection**: Webcam capture & online model retraining
- `/about` - **About & User Manual**: Comprehensive guide & tech stack details

## API Endpoints

### `/api/predict` (POST)
Predict gesture from hand landmarks
```json
{
  "landmarks": [x1, y1, x2, y2, ...]
}
```

### `/api/save_gesture` (POST)
Save gesture data for training
```json
{
  "landmarks": [x1, y1, x2, y2, ...],
  "label": "gesture_name"
}
```

### `/api/retrain` (POST)
Retrain the model with new data
```json
{}
```

## File Structure

```
SignDetection/
├── app.py                 # Main Flask web application
├── train_model.py         # Model training script
├── detect_sign.py         # Desktop detection script
├── collect_data.py        # Desktop data collection script
├── requirements.txt       # Python dependencies
├── model.pkl             # Trained Random Forest model
├── gestures.csv          # Training dataset
├── templates/            # HTML templates
│   ├── index.html        # Home page
│   ├── detect.html       # Real-time detection view
│   ├── voice_to_sign.html# Voice to sign view
│   ├── letter_to_sign.html# Letter to sign view
│   ├── collect.html      # Data collection & retraining view
│   └── about.html        # System manual & details view
└── static/               # Custom CSS styles
    └── style.css
```

## Technology Stack

- **Backend**: Flask (Python)
- **Frontend**: HTML5, CSS3, JavaScript
- **ML**: scikit-learn, MediaPipe
- **Computer Vision**: OpenCV, MediaPipe
- **UI Framework**: Bootstrap 5
- **Icons**: Font Awesome

## Troubleshooting

### Camera Not Working:
- Ensure camera permissions are granted
- Try HTTPS instead of HTTP
- Check if camera is being used by another application

### Model Not Loading:
- Run `python train_model.py` to create model
- Ensure `gestures.csv` exists with training data
- Check file permissions

### Slow Performance:
- Reduce MediaPipe model complexity
- Close other applications using camera

## License

This project is for educational and research purposes.

## Contributing

Feel free to submit issues and enhancement requests!

---

**SILEXA** - Making sign language accessible through technology 🤟
