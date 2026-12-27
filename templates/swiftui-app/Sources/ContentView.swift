import SwiftUI

struct ContentView: View {
    @State private var count = 0

    var body: some View {
        VStack(spacing: 16) {
            Text("Hello, {{APP_NAME}}!")
                .font(.largeTitle)
                .fontWeight(.bold)
            Text("Tapped \(count) times")
                .foregroundStyle(.secondary)
            Button("Tap me") {
                count += 1
            }
            .buttonStyle(.borderedProminent)
        }
        .padding()
    }
}

#Preview {
    ContentView()
}
